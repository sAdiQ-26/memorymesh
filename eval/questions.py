"""Retrieval benchmark: does `ask()` answer, keep the question's constraints, or abstain?

    .venv/bin/python -m eval.questions                 # validation set, current floor
    .venv/bin/python -m eval.questions --sweep         # validation set, try several floors
    .venv/bin/python -m eval.questions --split test    # the test set: run once, at the end

The relevance floor is tuned on the validation set (eval/questions_dev.yaml) only. The
test set (eval/questions_test.yaml) has its own memory and is run once with the chosen
floor. Each split loads its memory into a fresh in-memory database with the rule-based
extractor, at the dates given, with the clock fixed at `now`.

A question is correct when:
- expect:     the system answered and the first answer's top value is that value;
- expect_all: the system answered and every listed value is among the answers;
- history:    the history values, oldest first, are exactly these;
- abstain:    the system abstained (nothing found, no history).
"""

from __future__ import annotations

import argparse
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

import yaml

from memorymesh.core.db import init_db, make_engine, make_session_factory
from memorymesh.core.timeutil import FixedClock
from memorymesh.engine.pipeline import IngestionPipeline
from memorymesh.retrieval import ranking
from memorymesh.retrieval.query import QueryService

HERE = Path(__file__).parent
SPLITS = {"dev": HERE / "questions_dev.yaml", "test": HERE / "questions_test.yaml"}
SWEEP = [round(0.05 * i, 2) for i in range(21)]  # 0.0, 0.05, ..., 1.0
# How the floor is chosen from the sweep (fixed before the sweep was run): the midpoint of
# the widest band of consecutive floors that has the best validation accuracy.


@dataclass
class Outcome:
    question: str
    kind: str
    correct: bool
    abstained: bool
    should_abstain: bool
    got: str


def abstained_of(response) -> bool:
    return bool(getattr(response, "abstained", None)) or (
        not any(a.found for a in response.answers) and not response.history)


def values_of(response) -> list[str]:
    values = []
    for answer in response.answers:
        if answer.found:
            values += [answer.answer.value] + [a.value for a in answer.alternatives]
    return values


def judge(item: dict, response) -> Outcome:
    abstained = abstained_of(response)
    should = bool(item.get("abstain"))
    found = [a for a in response.answers if a.found]
    if "history" in item:
        got = [h.value for h in response.history]
        correct = got == [str(v) for v in item["history"]]
    elif "expect_all" in item:
        got = values_of(response)
        correct = not abstained and all(
            str(v).lower() in {g.lower() for g in got} for v in item["expect_all"])
    elif "expect" in item:
        got = found[0].answer.value if found else None
        correct = not abstained and got is not None and got.lower() == str(item["expect"]).lower()
    else:
        got = values_of(response)
        correct = abstained
    return Outcome(item["q"], item["type"], correct, abstained, should,
                   "abstained" if abstained and not got else str(got))


def run(split: str, floor: float) -> list[Outcome]:
    data = yaml.safe_load(SPLITS[split].read_text())
    engine = make_engine("sqlite://")
    init_db(engine)
    clock = FixedClock(str(data["now"]))
    try:
        with make_session_factory(engine)() as session:
            pipeline = IngestionPipeline(session, clock=clock)
            for text, source, when in data["memory"]:
                pipeline.ingest(text, source, event_time=str(when), recorded_at=str(when))
            try:
                service = QueryService(session, clock=clock, relevance_floor=floor)
            except TypeError:  # before item 4 there was no floor
                service = QueryService(session, clock=clock)
            return [judge(item, service.ask(item["q"])) for item in data["questions"]]
    finally:
        engine.dispose()


def summary(outcomes: list[Outcome]) -> dict:
    answerable = [o for o in outcomes if not o.should_abstain]
    unanswerable = [o for o in outcomes if o.should_abstain]
    return {
        "correct": sum(o.correct for o in outcomes), "total": len(outcomes),
        "wrong_answers": sum(not o.correct and not o.abstained for o in outcomes),
        "false_abstentions": sum(o.abstained for o in answerable),
        "missed_abstentions": sum(not o.abstained for o in unanswerable),
    }


def report(split: str, floor: float, outcomes: list[Outcome]) -> str:
    s = summary(outcomes)
    lines = [f"Split: {split} ({len(outcomes)} questions), relevance floor {floor}", "",
             "| Type | Questions | Correct |", "|---|---:|---:|"]
    by_kind: dict[str, list[Outcome]] = defaultdict(list)
    for o in outcomes:
        by_kind[o.kind].append(o)
    for kind in ("specific", "historical", "context", "profile", "no_memory"):
        group = by_kind.get(kind, [])
        lines.append(f"| {kind} | {len(group)} | {sum(o.correct for o in group)} |")
    lines.append(f"| all | {s['total']} | {s['correct']} |")
    lines += ["", f"Wrong answers (answered, but wrongly): {s['wrong_answers']}",
              f"False abstentions (abstained, but memory had the answer): "
              f"{s['false_abstentions']}",
              f"Missed abstentions (answered when it should have abstained): "
              f"{s['missed_abstentions']}", "", "Incorrect:"]
    lines += [f"- [{o.kind}] {o.question} -> {o.got}" for o in outcomes if not o.correct]
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--split", choices=sorted(SPLITS), default="dev")
    parser.add_argument("--floor", type=float, default=None)
    parser.add_argument("--sweep", action="store_true", help="validation set only")
    args = parser.parse_args()
    if args.sweep:
        if args.split != "dev":
            parser.error("the floor is tuned on the validation set only")
        print("| Floor | Correct | Wrong answers | False abstentions | Missed abstentions |")
        print("|---:|---:|---:|---:|---:|")
        for floor in SWEEP:
            s = summary(run("dev", floor))
            print(f"| {floor} | {s['correct']}/{s['total']} | {s['wrong_answers']} | "
                  f"{s['false_abstentions']} | {s['missed_abstentions']} |")
        return 0
    floor = ranking.RELEVANCE_FLOOR if args.floor is None and hasattr(
        ranking, "RELEVANCE_FLOOR") else (args.floor or 0.0)
    print(report(args.split, floor, run(args.split, floor)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
