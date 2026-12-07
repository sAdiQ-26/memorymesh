"""Run a held-out set and print a trace per item.

    .venv/bin/python -m eval.heldout > heldout_trace.txt          # v1: heldout_sadiq.jsonl
    .venv/bin/python -m eval.heldout eval/heldout_v2_sadiq.jsonl  # v2, or any other file

The labels are plain-English descriptions of the expected behaviour, so this script does
not score anything: it records what the system did, and a person grades each item
against its label. Fixed conventions, chosen before the first run:

- every item runs on a fresh in-memory database with the rule-based extractor;
- setup statements are recorded (and take effect) on SETUP_DATE;
- the item's statement is recorded on ITEM_DATE, which is also the reference date for
  relative dates ("yesterday", "last year"), and the clock is fixed there;
- items in the "irrelevant_query" group are questions: they go to recall(), not remember().
"""

from __future__ import annotations

import argparse
import json
from datetime import datetime
from pathlib import Path

from sqlalchemy import select

from memorymesh.agent.tools import MemoryTools
from memorymesh.core.db import init_db, make_engine, make_session_factory
from memorymesh.core.models import Claim
from memorymesh.core.timeutil import FixedClock, fmt

PATH = Path(__file__).with_name("heldout_sadiq.jsonl")
SETUP_DATE = datetime(2024, 1, 1)
ITEM_DATE = datetime(2026, 12, 1)
QUESTION_GROUPS = {"irrelevant_query"}


def claims_table(session) -> list[str]:
    rows = []
    for c in session.scalars(select(Claim).order_by(Claim.id)):
        hedged = any(e.hedged for e in c.evidence)
        rows.append(f"#{c.id} {c.subject.canonical_name} {c.predicate}={c.object_value!r}"
                    f"{' ' + json.dumps(c.context) if c.context else ''} "
                    f"[{fmt(c.valid_from)}, {fmt(c.valid_to)}) {c.status} "
                    f"conf={c.confidence:.2f}{' hedged' if hedged else ''}"
                    f"{' STALE' if c.is_stale else ''}")
    return rows


def run_item(item: dict) -> list[str]:
    engine = make_engine("sqlite://")
    init_db(engine)
    out = [f"=== #{item['id']} [{item['group']}]", f"text: {item['text']}",
           f"expected: {item['expected']}"]
    try:
        with make_session_factory(engine)() as session:
            tools = MemoryTools(session, clock=FixedClock(ITEM_DATE))
            for line in item["setup"]:
                result = tools.remember(line, source="user", when=SETUP_DATE)
                out.append(f"setup: {line!r} -> " + "; ".join(
                    f"{d['outcome']} {d['action']}/{d['rule']}" for d in result["decisions"]))
            if item["group"] in QUESTION_GROUPS:
                answer = tools.recall(item["text"])
                out.append(f"recall: {answer['text']}")
                for a in answer["answers"]:
                    out.append(f"  answer: {a}")
            else:
                result = tools.remember(item["text"], source="user", when=ITEM_DATE)
                for d in result["decisions"]:
                    out.append(f"decision: {d['outcome']} {d['action']}/{d['rule']} "
                               f"segment={d['segment']!r}\n    reason: {d['reason']}")
                    out += [f"    follow-up: {f}" for f in d["follow_ups"]]
                out.append(f"not_understood={result['not_understood']} "
                           f"partial={result['partial']}")
            out.append("claims:")
            out += [f"  {row}" for row in claims_table(session)] or ["  (none)"]
    finally:
        engine.dispose()
    return out


def main() -> int:
    parser = argparse.ArgumentParser(description="Run a held-out set and print traces.")
    parser.add_argument("path", nargs="?", type=Path, default=PATH)
    path = parser.parse_args().path
    items = [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
    print(f"held-out file: {path.name}")
    for item in items:
        print("\n".join(run_item(item)) + "\n")
    print(f"{len(items)} items run; setup on {fmt(SETUP_DATE)}, items on {fmt(ITEM_DATE)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
