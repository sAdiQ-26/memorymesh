"""Timeline arithmetic for single-valued, time-varying predicates.

A slot (subject + predicate + context) has a timeline: an ordered list of
claims whose validity windows should not overlap. Supersession and
retroactive insertion are the same operation, "insert a window into the
timeline", so the resulting timeline does not depend on arrival order.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Protocol, Sequence


class TimelineItem(Protocol):
    id: int
    valid_from: datetime
    valid_to: datetime | None


@dataclass(frozen=True)
class Resume:
    """A clipped predecessor resumes after a bounded insert ends.

    Example: 3.10 held Jan-Jun; "ran 3.11 during April" splits it, so 3.10
    resumes from May until its original end.
    """

    source_claim_id: int
    valid_from: datetime
    valid_to: datetime | None


@dataclass(frozen=True)
class InsertionPlan:
    valid_from: datetime
    valid_to: datetime | None               # final end of the inserted window
    clip: list[tuple[int, datetime]] = field(default_factory=list)  # (claim id, new valid_to)
    predecessor_id: int | None = None       # claim directly before the insert
    successor_id: int | None = None         # earliest claim starting after the insert
    resume: Resume | None = None
    is_latest: bool = True                  # the insert becomes the current value


def plan_insertion(
    timeline: Sequence[TimelineItem],
    valid_from: datetime,
    valid_to: datetime | None = None,
) -> InsertionPlan:
    """Work out how inserting [valid_from, valid_to) changes a timeline.

    Rules:
    - The insert ends where the next later-starting claim begins, or at its own
      explicit end if that comes first.
    - Any claim that started earlier and is still open at `valid_from` is
      clipped to end at `valid_from`.
    - If the insert is bounded and leaves a gap the clipped claim used to
      cover, that claim resumes for the remainder (see Resume).

    Pure function: it reads the timeline and returns a plan; nothing is mutated.
    """
    def order(claim: TimelineItem):
        return (claim.valid_from, claim.id)

    later = sorted((c for c in timeline if c.valid_from > valid_from), key=order)
    successor = later[0] if later else None

    end = valid_to
    if successor is not None and (end is None or end > successor.valid_from):
        end = successor.valid_from

    overlapping = sorted(
        (c for c in timeline
         if c.valid_from < valid_from and (c.valid_to is None or c.valid_to > valid_from)),
        key=order,
    )
    predecessor = overlapping[-1] if overlapping else None
    if predecessor is None:
        adjacent = sorted((c for c in timeline if c.valid_to == valid_from), key=order)
        predecessor = adjacent[-1] if adjacent else None

    resume = None
    if end is not None and len(overlapping) == 1:
        clipped = overlapping[0]
        covered_past_end = clipped.valid_to is None or clipped.valid_to > end
        gap_after_insert = successor is None or successor.valid_from > end
        if covered_past_end and gap_after_insert:
            resume = Resume(clipped.id, end, clipped.valid_to)

    return InsertionPlan(
        valid_from=valid_from,
        valid_to=end,
        clip=[(c.id, valid_from) for c in overlapping],
        predecessor_id=predecessor.id if predecessor else None,
        successor_id=successor.id if successor else None,
        resume=resume,
        is_latest=successor is None and end is None,
    )
