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


class Extractor(Protocol):
    name: str

    def extract(self, text: str, reference_time: datetime | None = None) -> list[ExtractedClaim]:
        """Return zero or more candidate claims found in `text`."""
        ...


class Verdict(str, Enum):
    CONTRADICTORY = "contradictory"
    COMPATIBLE = "compatible"
    UNSURE = "unsure"


class ConflictJudge(Protocol):
    def judge(self, new_statement: str, existing_statement: str) -> Verdict:
        """Say whether two statements about the same subject can both be true."""
        ...
