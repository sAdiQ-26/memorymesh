"""Decision benchmark: run labelled statement sequences and score each action.

    .venv/bin/python -m eval.run                 # markdown report on stdout
    .venv/bin/python -m eval.run --json          # machine-readable
    .venv/bin/python -m eval.run --env-extractor # extractor chosen by MEMORYMESH_EXTRACTOR

Each sequence in cases.yaml runs on a fresh in-memory database with the
rule-based extractor and a fixed clock, so the numbers are reproducible and
need no API key. For each statement the decision of its first extracted claim
is compared with the hand-written label. A statement with no claim counts as
UNPARSED.
"""

from __future__ import annotations

import argparse
import json
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from memorymesh.core.db import init_db, make_engine, make_session_factory
from memorymesh.core.timeutil import FixedClock
from memorymesh.engine.pipeline import IngestionPipeline, SourceInput
from memorymesh.extraction import build_extractor
from memorymesh.extraction.base import Extractor
from memorymesh.extraction.entities import EntityResolver
from memorymesh.extraction.rule_based import RuleBasedExtractor

CASES_PATH = Path(__file__).with_name("cases.yaml")
CLOCK_NOW = "2025-09-01"


@dataclass
class Outcome:
    sequence: str
    split: str
    step: int
    text: str
    expected: str
    actual: str
    rule: str


@dataclass
class Scores:
    """Per-label precision and recall over a list of outcomes."""

    outcomes: list[Outcome]
    per_label: dict[str, dict] = field(default_factory=dict)

    def __post_init__(self) -> None:
        tp, fp, fn = Counter(), Counter(), Counter()
        for o in self.outcomes:
            if o.expected == o.actual:
                tp[o.expected] += 1
            else:
                fp[o.actual] += 1
                fn[o.expected] += 1
        labels = sorted(set(tp) | set(fp) | set(fn))
        for label in labels:
            predicted, relevant = tp[label] + fp[label], tp[label] + fn[label]
            self.per_label[label] = {
                "support": relevant, "predicted": predicted, "correct": tp[label],
                "precision": tp[label] / predicted if predicted else None,
                "recall": tp[label] / relevant if relevant else None,
            }

    @property
    def accuracy(self) -> float:
        if not self.outcomes:
            return 0.0
        return sum(o.expected == o.actual for o in self.outcomes) / len(self.outcomes)


def load_cases(path: Path = CASES_PATH) -> dict:
    with open(path, encoding="utf-8") as handle:
        return yaml.safe_load(handle)


def _date(value) -> str | None:
    return None if value is None else str(value)


def run_sequence(sequence: dict, sources: dict, extractor: Extractor | None = None
                 ) -> list[Outcome]:
    engine = make_engine("sqlite://")
    init_db(engine)
    outcomes: list[Outcome] = []
    try:
        with make_session_factory(engine)() as session:
            pipeline = IngestionPipeline(session, extractor=extractor or RuleBasedExtractor(),
                                         clock=FixedClock(CLOCK_NOW))
            resolver = EntityResolver(session)
            for entity in sequence.get("entities", []):
                resolver.upsert(entity["name"], entity.get("type"), entity.get("aliases", ()),
                                _date(entity.get("exists_from")))
            session.commit()
            for index, step in enumerate(sequence["steps"], start=1):
                text, source_key, when, expected = step[:4]
                extras = step[4] if len(step) > 4 else {}
                result = pipeline.ingest(
                    text, SourceInput(**sources[source_key]), event_time=_date(when),
                    recorded_at=_date(extras.get("recorded_at", when)),
                    valid_to=_date(extras.get("valid_to")), context=extras.get("context"),
                )[0]
                outcomes.append(Outcome(sequence["id"], sequence["split"], index, text,
                                        expected, result.decision.action, result.decision.rule))
    finally:
        engine.dispose()
    return outcomes


def run_benchmark(cases: dict | None = None, extractor: Extractor | None = None
                  ) -> list[Outcome]:
    cases = cases or load_cases()
    outcomes: list[Outcome] = []
    for sequence in cases["sequences"]:
        outcomes.extend(run_sequence(sequence, cases["sources"], extractor))
    return outcomes


def _pct(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.2f}"


def markdown_report(outcomes: list[Outcome]) -> str:
    lines: list[str] = []
    splits = sorted({o.split for o in outcomes}, key=lambda s: (s != "core", s))
    lines.append("| Split | Sequences | Statements | Correct | Accuracy |")
    lines.append("|---|---:|---:|---:|---:|")
    for split in splits + ["all"]:
        subset = [o for o in outcomes if split in ("all", o.split)]
        scores = Scores(subset)
        sequences = len({o.sequence for o in subset})
        correct = sum(o.expected == o.actual for o in subset)
        lines.append(f"| {split} | {sequences} | {len(subset)} | {correct} | "
                     f"{scores.accuracy:.2f} |")
    for split in splits + ["all"]:
        scores = Scores([o for o in outcomes if split in ("all", o.split)])
        lines += ["", f"Per action, {split}:", "",
                  "| Action | Labelled | Predicted | Correct | Precision | Recall |",
                  "|---|---:|---:|---:|---:|---:|"]
        for label, row in scores.per_label.items():
            lines.append(f"| {label} | {row['support']} | {row['predicted']} | {row['correct']} "
                         f"| {_pct(row['precision'])} | {_pct(row['recall'])} |")
    wrong = [o for o in outcomes if o.expected != o.actual]
    lines += ["", f"Mismatches ({len(wrong)}):", ""]
    lines += [f"- `{o.sequence}` step {o.step} ({o.split}): expected {o.expected}, got "
              f"{o.actual} (`{o.rule}`): \"{o.text}\"" for o in wrong] or ["- none"]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--json", action="store_true", help="print JSON instead of markdown")
    parser.add_argument("--env-extractor", action="store_true",
                        help="use the extractor configured by MEMORYMESH_EXTRACTOR (may call an "
                             "API; it falls back to rule-based on any failure)")
    args = parser.parse_args(argv)
    extractor = build_extractor() if args.env_extractor else None
    if extractor is not None:
        print(f"extractor: {getattr(extractor, 'name', type(extractor).__name__)}\n")
    outcomes = run_benchmark(extractor=extractor)
    if args.json:
        payload = {
            "outcomes": [o.__dict__ for o in outcomes],
            "accuracy": {split: Scores([o for o in outcomes if split in ("all", o.split)])
                         .accuracy for split in ("core", "paraphrase", "all")},
        }
        print(json.dumps(payload, indent=2))
    else:
        print(markdown_report(outcomes))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
