"""Runs the demo scenario and builds a readable report.

    python -m memorymesh.demo            # in-memory database, prints the report
    python -m memorymesh.demo --db sqlite:///demo.db   # keep the result on disk

Needs no API key: it uses the rule-based extractor.
"""

from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass, field
from pathlib import Path

import yaml
from sqlalchemy import select
from sqlalchemy.orm import Session

from memorymesh.core.db import make_engine, make_session_factory, reset_db
from memorymesh.core.models import Claim, DecisionLog, Entity
from memorymesh.core.schemas import QueryAnswer, QueryResponse
from memorymesh.core.timeutil import FixedClock, fmt, to_naive_utc
from memorymesh.engine.pipeline import IngestionPipeline, IngestResult, SourceInput
from memorymesh.extraction.base import DependencyCondition
from memorymesh.graph.graph_store import display_status
from memorymesh.retrieval.query import QueryService

SCENARIO_PATH = Path(__file__).with_name("scenario.yaml")

CASES = {
    1: "Supersession", 2: "Retroactive insert", 3: "Context coexistence",
    4: "Unresolved contradiction", 5: "Rejection", 6: "Corroboration",
    7: "Refinement", 8: "Dependency staleness", 9: "Bitemporal query",
}


@dataclass
class StepReport:
    index: int
    case: int
    title: str
    kind: str                       # ingest | ask
    text: str
    source: str | None = None
    recorded_at: str | None = None
    outcome: str = ""               # decision action, or the answer value
    details: list[str] = field(default_factory=list)
    checks: list[tuple[str, bool]] = field(default_factory=list)  # (description, passed)

    @property
    def ok(self) -> bool:
        return all(passed for _, passed in self.checks)


@dataclass
class DemoReport:
    now: str
    steps: list[StepReport]
    final_state: list[str]

    @property
    def passed(self) -> bool:
        return all(step.ok for step in self.steps)

    def to_dict(self) -> dict:
        return {
            "now": self.now, "passed": self.passed,
            "checks_passed": sum(ok for s in self.steps for _, ok in s.checks),
            "checks_total": sum(len(s.checks) for s in self.steps),
            "steps": [{**asdict(s), "ok": s.ok} for s in self.steps],
            "final_state": self.final_state,
        }


def load_scenario(path: Path | str | None = None) -> dict:
    with open(path or SCENARIO_PATH, encoding="utf-8") as handle:
        return yaml.safe_load(handle)


def _decision_lines(result: IngestResult) -> list[str]:
    log = result.decision
    lines = [log.reason]
    for claim_id, after in log.confidence_after.items():
        before = log.confidence_before.get(claim_id)
        if before is None:
            lines.append(f"confidence: claim #{claim_id} starts at {after:.2f}")
        elif abs(before - after) > 1e-9:
            lines.append(f"confidence: claim #{claim_id} {before:.2f} -> {after:.2f}")
    for follow_up in result.follow_ups:
        lines.append(f"then {follow_up.action} ({follow_up.rule}): {follow_up.reason}")
    return lines


def _run_ingest(step: dict, report: StepReport, pipeline: IngestionPipeline,
                sources: dict[str, SourceInput]) -> None:
    spec = dict(step["ingest"])
    source = sources[spec.pop("source")]
    text = spec.pop("text")
    conditions = [DependencyCondition(**d) for d in spec.pop("depends_on", [])]
    results = pipeline.ingest(text, source, depends_on=conditions, **spec)

    report.text, report.source = text, source.name
    report.recorded_at = fmt(results[0].decision.recorded_at)
    report.outcome = ", ".join(f"{r.decision.action} ({r.decision.rule})" for r in results)
    for result in results:
        report.details.extend(_decision_lines(result))
    if "expect" in step:
        actions = [r.decision.action for r in results]
        report.checks.append((f"decision is {step['expect']}", actions == [step["expect"]]))
    if "expect_follow_up" in step:
        follow_ups = [f.action for r in results for f in r.follow_ups]
        report.checks.append((f"triggers {step['expect_follow_up']}",
                              step["expect_follow_up"] in follow_ups))


def _run_ask(step: dict, report: StepReport, query: QueryService) -> None:
    response: QueryResponse = query.ask(step["ask"])
    report.text = step["ask"]
    parsed = response.parsed
    valid = fmt(parsed.as_of_valid_time) if parsed.as_of_valid_time else "now"
    record = (fmt(parsed.as_of_record_time) if parsed.as_of_record_time
              else "latest knowledge")
    report.details.append(
        f"parsed as: subject={parsed.subject}, predicate={parsed.predicate}, "
        f"context={parsed.context or '{}'}, valid time={valid}, record time={record}, "
        f"mode={parsed.mode}")

    if "expect_history" in step:
        values = [entry.value for entry in response.history]
        report.outcome = f"{len(response.history)} entries"
        for entry in response.history:
            report.details.append(
                f"{entry.value:<8} {fmt(entry.valid_from)} to {fmt(entry.valid_to):<10} "
                f"{entry.status:<10} confidence {entry.confidence:.2f}  "
                f"sources: {', '.join(entry.sources)}")
        report.checks.append((f"history is {step['expect_history']}",
                              values == step["expect_history"]))
        return

    answer: QueryAnswer | None = response.answers[0] if response.answers else None
    top = answer.answer if answer else None
    report.outcome = top.value if top else "no answer"
    report.details.append(answer.text if answer else "No answer.")
    if "expect_value" in step:
        report.checks.append((f"answer is {step['expect_value']}",
                              top is not None and top.value == str(step["expect_value"])))
    if "expect_status" in step:
        report.checks.append((f"status is {step['expect_status']}",
                              top is not None and top.status == step["expect_status"]))
    if "expect_stale" in step:
        report.checks.append((f"stale flag is {step['expect_stale']}",
                              top is not None and top.is_stale == step["expect_stale"]))
    if "expect_conflicts" in step:
        count = len(answer.open_conflicts) if answer else 0
        report.checks.append((f"{step['expect_conflicts']} open conflict(s) attached",
                              count == step["expect_conflicts"]))
    if "expect_sources" in step:
        count = len(top.sources) if top else 0
        report.checks.append((f"{step['expect_sources']} independent sources",
                              count == step["expect_sources"]))


def _final_state(session: Session) -> list[str]:
    lines = []
    for entity in session.scalars(select(Entity).order_by(Entity.id)):
        claims = session.scalars(
            select(Claim).where(Claim.subject_entity_id == entity.id)
            .order_by(Claim.predicate, Claim.context_key, Claim.valid_from, Claim.id)).all()
        if not claims:
            continue
        lines.append(f"{entity.canonical_name}")
        for claim in claims:
            scope = f" {claim.context}" if claim.context else ""
            lines.append(
                f"  #{claim.id:<3} {claim.predicate:<22} {claim.object_value:<22} "
                f"{fmt(claim.valid_from)} to {fmt(claim.valid_to):<10} "
                f"{display_status(claim):<10} conf {claim.confidence:.2f}{scope}")
    claim_count = len(session.scalars(select(Claim.id)).all())
    decision_count = len(session.scalars(select(DecisionLog.id)).all())
    lines.append(f"{claim_count} claims and {decision_count} decision_log rows stored.")
    return lines


def run_scenario(session: Session, scenario: dict | None = None, extractor=None,
                 judge=None) -> DemoReport:
    """Run the scenario against `session` (expected to be an empty database)."""
    scenario = scenario or load_scenario()
    clock = FixedClock(scenario["now"])
    pipeline = IngestionPipeline(session, extractor=extractor, judge=judge, clock=clock)
    query = QueryService(session, clock=clock)

    for entity in scenario.get("entities", []):
        pipeline.entities.upsert(entity["name"], type=entity.get("type"),
                                 aliases=entity.get("aliases", []),
                                 exists_from=entity.get("exists_from"))
    sources = {key: SourceInput(**spec) for key, spec in scenario.get("sources", {}).items()}
    for source in sources.values():
        pipeline.get_or_create_source(source)
    session.commit()

    steps: list[StepReport] = []
    for index, step in enumerate(scenario["steps"], start=1):
        kind = "ingest" if "ingest" in step else "ask"
        report = StepReport(index=index, case=step.get("case", 0), title=step.get("title", ""),
                            kind=kind, text="")
        if kind == "ingest":
            _run_ingest(step, report, pipeline, sources)
        else:
            _run_ask(step, report, query)
        steps.append(report)
    return DemoReport(now=fmt(to_naive_utc(scenario["now"])), steps=steps,
                      final_state=_final_state(session))


def format_report(report: DemoReport) -> str:
    lines = [
        "MemoryMesh demo: conflict-aware memory, rule-based extractor, no API keys",
        f"Simulated today: {report.now}",
        "=" * 78,
    ]
    for step in report.steps:
        case = f"case {step.case}: {CASES.get(step.case, '')}"
        lines.append("")
        lines.append(f"[{step.index:02d}] {step.title}  ({case})")
        if step.kind == "ingest":
            lines.append(f"     {step.source}, recorded {step.recorded_at}: \"{step.text}\"")
            lines.append(f"     => {step.outcome}")
        else:
            lines.append(f"     Q: {step.text}")
            lines.append(f"     => {step.outcome}")
        for detail in step.details:
            lines.append(f"        {detail}")
        for description, passed in step.checks:
            lines.append(f"        [{'ok' if passed else 'MISMATCH'}] {description}")

    lines += ["", "=" * 78, "Final memory state", "-" * 78, *report.final_state, ""]
    data = report.to_dict()
    verdict = "all expectations met" if report.passed else "SOME EXPECTATIONS NOT MET"
    lines.append(f"{data['checks_passed']} of {data['checks_total']} checks passed: {verdict}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run the MemoryMesh demo scenario.")
    parser.add_argument("--db", default="sqlite://",
                        help="SQLAlchemy URL; default is an in-memory database. "
                             "The database is wiped before the run.")
    parser.add_argument("--scenario", default=None, help="path to a scenario YAML file")
    args = parser.parse_args(argv)

    engine = make_engine(args.db)
    reset_db(engine)
    with make_session_factory(engine)() as session:
        report = run_scenario(session, load_scenario(args.scenario))
    print(format_report(report))
    return 0 if report.passed else 1
