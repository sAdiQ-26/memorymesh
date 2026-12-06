"""Extraction scorer: does the rule-based extractor return the labelled claims?

    .venv/bin/python -m eval.extraction                 # dev set, summary per tag
    .venv/bin/python -m eval.extraction --mismatches    # also list every wrong item

Scores eval/extraction_dev.yaml (see its header). An item is correct when the set
of extracted claims equals the labelled set: subject, predicate, value, context,
hedged, negated and the validity dates. No database and no API key are needed.
"""

from __future__ import annotations

import argparse
from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

import yaml

from memorymesh.core.timeutil import UNKNOWN_START, to_naive_utc
from memorymesh.extraction.base import extract_segments
from memorymesh.extraction.rule_based import RuleBasedExtractor

DEV_PATH = Path(__file__).with_name("extraction_dev.yaml")

ClaimKey = tuple  # (subject, predicate, value, context items, hedged, negated, from, to)


def _date(value) -> datetime | None:
    if value in (None, ""):
        return None
    if value == "unknown":
        return UNKNOWN_START
    if isinstance(value, date) and not isinstance(value, datetime):
        return datetime(value.year, value.month, value.day)
    return to_naive_utc(value)


def expected_key(claim: dict) -> ClaimKey:
    context = {str(k).lower(): str(v).lower() for k, v in (claim.get("context") or {}).items()}
    return (claim["subject"], claim["predicate"], str(claim["value"]),
            tuple(sorted(context.items())), bool(claim.get("hedged", False)),
            bool(claim.get("negated", False)), _date(claim.get("valid_from")),
            _date(claim.get("valid_to")))


def extracted_key(claim) -> ClaimKey:
    context = {str(k).lower(): str(v).lower() for k, v in (claim.context or {}).items()}
    return (claim.subject, claim.predicate, claim.object_value, tuple(sorted(context.items())),
            bool(getattr(claim, "hedged", False)), bool(getattr(claim, "negated", False)),
            claim.valid_from, claim.valid_to)


@dataclass
class ItemResult:
    text: str
    tag: str
    correct: bool
    expected: list[ClaimKey]
    got: list[ClaimKey]
    expected_problem: str | None
    got_problem: str | None


def score_item(item: dict, default_ref: datetime, extractor=None) -> ItemResult:
    extractor = extractor or RuleBasedExtractor()
    ref = _date(item.get("ref")) or default_ref
    segments = extract_segments(extractor, item["text"], ref)
    got = sorted((extracted_key(c) for s in segments for c in s.claims), key=repr)
    expected = sorted((expected_key(c) for c in item.get("claims") or []), key=repr)
    problems = {s.problem for s in segments if s.problem}
    got_problem = next(iter(problems)) if not got and len(problems) == 1 else None
    correct = got == expected
    if not expected:
        correct = not got and got_problem == item.get("problem")
    return ItemResult(item["text"], item.get("tag", ""), correct, expected, got,
                      item.get("problem"), got_problem)


def score_file(path: Path = DEV_PATH) -> list[ItemResult]:
    data = yaml.safe_load(path.read_text())
    default_ref = _date(data.get("default_ref")) or datetime(2026, 12, 1)
    return [score_item(item, default_ref) for item in data["items"]]


def report(results: list[ItemResult], mismatches: bool = False) -> str:
    total = Counter(r.tag for r in results)
    right = Counter(r.tag for r in results if r.correct)
    lines = ["| Tag | Items | Correct |", "|---|---:|---:|"]
    lines += [f"| {tag} | {total[tag]} | {right[tag]} |" for tag in sorted(total)]
    lines.append(f"| all | {len(results)} | {sum(right.values())} |")
    if mismatches:
        wrong = [r for r in results if not r.correct]
        lines.append(f"\nMismatches ({len(wrong)}):")
        for r in wrong:
            lines.append(f"- [{r.tag}] {r.text}\n    expected: {r.expected or r.expected_problem}"
                         f"\n    got:      {r.got or r.got_problem}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Score the rule-based extractor.")
    parser.add_argument("--file", type=Path, default=DEV_PATH)
    parser.add_argument("--mismatches", action="store_true", help="list every wrong item")
    args = parser.parse_args(argv)
    print(report(score_file(args.file), args.mismatches))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
