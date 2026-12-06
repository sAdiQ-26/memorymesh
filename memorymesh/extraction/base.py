"""Interfaces for turning text into candidate claims and for judging conflicts.

Two separate jobs, two separate interfaces:
- Extractor: text -> candidate claims. Always needed.
- ConflictJudge: an optional tie-breaker the rule engine may consult. The
  rule engine never depends on it.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Protocol


@dataclass
class DependencyCondition:
    """`entity`'s `predicate` must satisfy `operator value` for a claim to hold.

    `entity=None` means "the claim's own subject".
    """

    predicate: str
    operator: str
    value: str
    entity: str | None = None


@dataclass
class ExtractedClaim:
    subject: str
    predicate: str
    object_value: str
    subject_type: str = "thing"
    context: dict = field(default_factory=dict)
    valid_from: datetime | None = None
    valid_to: datetime | None = None
    extraction_confidence: float = 0.95
    dependencies: list[DependencyCondition] = field(default_factory=list)
    raw_text: str = ""
    # hedged: the statement was uncertain ("maybe", "I think"); confidence is lowered too.
    hedged: bool = False
    # negated: the statement says the fact no longer holds ("no longer uses Python 3.9").
    # It is never stored as a positive fact; the pipeline turns it into an END decision.
    # object_value "" means "whatever the current value is" ("doesn't use Postgres").
    negated: bool = False
    # never: a negation that says the fact never held at all ("has never lived in Pune"),
    # so it cannot be the end of a claim that says it did.
    never: bool = False
    method: str = "rule"   # rule | llm | fallback (rule-based, after the LLM found nothing)
    span_start: int | None = None   # character offsets in the ingested text
    span_end: int | None = None


class Extractor(Protocol):
    name: str

    def extract(self, text: str, reference_time: datetime | None = None) -> list[ExtractedClaim]:
        """Return zero or more candidate claims found in `text`."""
        ...


# Why a segment produced no claim. The pipeline logs each such segment as UNPARSED.
UNPARSED = "unparsed"    # no pattern matched
AMBIGUOUS = "ambiguous"  # a pattern matched, but it is unclear who or what it is about


@dataclass
class Segment:
    """One piece of an input text and what was understood in it.

    `start` and `end` are character offsets into the original text, so
    text[start:end] == segment.text. When `claims` is empty, `problem` is UNPARSED or
    AMBIGUOUS and `detail` explains it in words.
    """

    text: str
    start: int
    end: int
    claims: list[ExtractedClaim] = field(default_factory=list)
    problem: str | None = None
    detail: str = ""


def whole_text_segment(text: str, claims: list[ExtractedClaim]) -> Segment:
    """The whole text as one segment, for extractors that do not split text."""
    start = len(text) - len(text.lstrip())
    end = len(text.rstrip())
    if claims:
        return Segment(text[start:end], start, max(start, end), claims)
    return Segment(text[start:end], start, max(start, end), [], UNPARSED,
                   "no claim could be extracted from this text")


def extract_segments(extractor: Extractor, text: str,
                     reference_time: datetime | None = None) -> list[Segment]:
    """Split `text` into segments with any extractor; always at least one segment.

    Extractors with their own `extract_segments` (the rule-based one) split text
    into sentences. Others are treated as reading the whole text as one segment.
    """
    own = getattr(extractor, "extract_segments", None)
    segments = own(text, reference_time) if own else [
        whole_text_segment(text, extractor.extract(text, reference_time))]
    segments = segments or [whole_text_segment(text, [])]
    for segment in segments:
        for claim in segment.claims:
            if claim.span_start is None:
                claim.span_start, claim.span_end = segment.start, segment.end
    return segments


class Verdict(str, Enum):
    CONTRADICTORY = "contradictory"
    COMPATIBLE = "compatible"
    UNSURE = "unsure"


class ConflictJudge(Protocol):
    def judge(self, new_statement: str, existing_statement: str) -> Verdict:
        """Say whether two statements about the same subject can both be true."""
        ...
