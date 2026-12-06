"""Confidence model. Formulas are documented in ARCHITECTURE.md.

A claim's stored confidence is always recomputed from its evidence rows and
its open conflicts; it is never nudged incrementally. Time decay is applied
when reading, never written back.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from memorymesh.core.models import Claim, ClaimEvidence, Conflict, ConflictStatus
from memorymesh.core.predicates import PredicateRegistry, PredicateSpec

CONTRADICTION_WEIGHT = 0.5  # how hard an opposing claim pulls confidence down


def _clamp(value: float) -> float:
    return max(0.0, min(1.0, value))


def evidence_strength(reliability: float, extraction_confidence: float) -> float:
    """Strength of one statement: how reliable the source is times how sure the extraction was."""
    return _clamp(reliability) * _clamp(extraction_confidence)


def noisy_or(strengths: list[float]) -> float:
    """Combined belief from independent supporting sources: 1 - prod(1 - s_i)."""
    remaining = 1.0
    for strength in strengths:
        remaining *= 1.0 - _clamp(strength)
    return 1.0 - remaining


def independent_strengths(evidence: list[ClaimEvidence]) -> dict[int, float]:
    """Best strength per source. Repeats from one source are not independent support."""
    best: dict[int, float] = {}
    for item in evidence:
        strength = evidence_strength(item.source.reliability, item.extraction_confidence)
        best[item.source_id] = max(best.get(item.source_id, 0.0), strength)
    return best


def support(claim: Claim) -> float:
    """Confidence from evidence alone, before any contradiction penalty."""
    return noisy_or(list(independent_strengths(claim.evidence).values()))


def source_count(claim: Claim) -> int:
    return len(independent_strengths(claim.evidence))


def contradiction_penalty(confidence: float, opponent_strengths: list[float]) -> float:
    """Lower confidence in proportion to each opposing claim's support."""
    for opponent in opponent_strengths:
        confidence *= 1.0 - CONTRADICTION_WEIGHT * _clamp(opponent)
    return confidence


def decay_factor(age_days: float, half_life_days: float | None) -> float:
    if not half_life_days or age_days <= 0:
        return 1.0
    return 0.5 ** (age_days / half_life_days)


def last_confirmed(claim: Claim, as_of_record_time: datetime | None = None) -> datetime:
    """When the claim was most recently observed to hold (latest evidence event time)."""
    times = [
        e.event_time for e in claim.evidence
        if as_of_record_time is None or e.recorded_at <= as_of_record_time
    ]
    return max(times) if times else claim.valid_from


def effective_confidence(
    confidence: float,
    spec: PredicateSpec,
    valid_to: datetime | None,
    confirmed_at: datetime,
    at: datetime,
) -> float:
    """Confidence as seen at time `at`.

    Decay applies only to time-varying predicates and only to open-ended
    claims: the longer since the value was last confirmed, the less sure we
    are it still holds. A closed (historical) window does not decay.
    """
    if not spec.time_varying or valid_to is not None:
        return confidence
    age_days = (at - confirmed_at).total_seconds() / 86400
    return confidence * decay_factor(age_days, spec.half_life_days)


def claim_effective_confidence(claim: Claim, registry: PredicateRegistry, at: datetime) -> float:
    return effective_confidence(
        claim.confidence, registry.get(claim.predicate), claim.valid_to,
        last_confirmed(claim), at,
    )


def open_opponents(session: Session, claim: Claim) -> list[Claim]:
    """Claims in an unresolved conflict with `claim`."""
    conflicts = session.scalars(
        select(Conflict).where(
            Conflict.status == ConflictStatus.OPEN.value,
            or_(Conflict.claim_a_id == claim.id, Conflict.claim_b_id == claim.id),
        )
    ).all()
    ids = {c.claim_b_id if c.claim_a_id == claim.id else c.claim_a_id for c in conflicts}
    return [session.get(Claim, i) for i in sorted(ids)]


def recompute(session: Session, claim: Claim) -> float:
    """Recompute and store a claim's confidence from evidence and open conflicts."""
    opponents = [support(o) for o in open_opponents(session, claim)]
    claim.confidence = round(contradiction_penalty(support(claim), opponents), 6)
    return claim.confidence
