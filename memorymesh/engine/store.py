"""Small persistence helpers shared by the pipeline and the dependency manager.

Every write path goes through these so the invariants hold in one place:
edges are deduplicated, and each change to a claim's mutable state appends a
revision row.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from memorymesh.core.models import BELIEVED, Claim, ClaimRevision, DecisionLog, Edge, EdgeType


def add_edge(
    session: Session, type: EdgeType, src_kind: str, src_id: int, dst_kind: str, dst_id: int,
    decision: DecisionLog | None, at: datetime,
) -> Edge:
    existing = session.scalars(
        select(Edge).where(
            Edge.type == type.value, Edge.src_kind == src_kind, Edge.src_id == src_id,
            Edge.dst_kind == dst_kind, Edge.dst_id == dst_id,
        )
    ).first()
    if existing is not None:
        return existing
    edge = Edge(type=type.value, src_kind=src_kind, src_id=src_id, dst_kind=dst_kind,
                dst_id=dst_id, decision_id=decision.id if decision else None, created_at=at)
    session.add(edge)
    session.flush()
    return edge


def snapshot(
    session: Session, claim: Claim, decision: DecisionLog | None, at: datetime
) -> ClaimRevision | None:
    """Append a revision if the claim's mutable state differs from its last revision."""
    last = session.scalars(
        select(ClaimRevision).where(ClaimRevision.claim_id == claim.id)
        .order_by(ClaimRevision.id.desc())
    ).first()
    state = (claim.valid_from, claim.valid_to, claim.status, round(claim.confidence, 6),
             claim.is_stale, claim.stale_reason)
    if last is not None and state == (
        last.valid_from, last.valid_to, last.status, round(last.confidence, 6),
        last.is_stale, last.stale_reason,
    ):
        return None
    revision = ClaimRevision(
        claim_id=claim.id, valid_from=claim.valid_from, valid_to=claim.valid_to,
        status=claim.status, confidence=claim.confidence, is_stale=claim.is_stale,
        stale_reason=claim.stale_reason, recorded_at=at,
        decision_id=decision.id if decision else None,
    )
    session.add(revision)
    session.flush()
    return revision


def revision_as_of(session: Session, claim_id: int, record_time: datetime
                   ) -> ClaimRevision | None:
    """The claim's state as the system knew it at `record_time`.

    The last revision written (insert order) among those recorded by then. Not the
    latest supplied record time: a backdated write appends a revision with an earlier
    `recorded_at` than revisions written before it (Decision 61).
    """
    return session.scalars(
        select(ClaimRevision).where(ClaimRevision.claim_id == claim_id,
                                    ClaimRevision.recorded_at <= record_time)
        .order_by(ClaimRevision.id.desc())
    ).first()


def believed_claims(
    session: Session, entity_id: int, predicate: str, context_key: str | None = None
) -> list[Claim]:
    """Believed claims for a subject and predicate, oldest first.

    `context_key=None` means every context; "" means only unscoped claims.
    """
    query = select(Claim).where(
        Claim.subject_entity_id == entity_id, Claim.predicate == predicate,
        Claim.status.in_(BELIEVED),
    )
    if context_key is not None:
        query = query.where(Claim.context_key == context_key)
    return list(session.scalars(query.order_by(Claim.valid_from, Claim.id)))
