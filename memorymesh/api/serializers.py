"""Turn ORM rows into API response models."""

from __future__ import annotations

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from memorymesh.core.models import (
    Action, Claim, ClaimRevision, Conflict, DecisionLog, Dependency, Edge, Entity,
)
from memorymesh.core.schemas import (
    ClaimDetail, ClaimOut, ConflictOut, DecisionOut, DependencyOut, EdgeOut, EvidenceOut,
    IngestResponse, IngestResultOut, IngestSummary, RevisionOut, SegmentOut, SourceOut,
)
from memorymesh.engine.pipeline import IngestResult
from memorymesh.graph import graph_store


def claim_out(claim: Claim) -> ClaimOut:
    return ClaimOut(
        id=claim.id, subject_entity_id=claim.subject_entity_id,
        subject=claim.subject.canonical_name, predicate=claim.predicate,
        value=claim.object_value, object_type=claim.object_type, raw_text=claim.raw_text,
        context=claim.context or {}, valid_from=claim.valid_from, valid_to=claim.valid_to,
        recorded_at=claim.recorded_at, retracted_at=claim.retracted_at, status=claim.status,
        is_stale=claim.is_stale, stale_reason=claim.stale_reason,
        rejection_reason=claim.rejection_reason, confidence=round(claim.confidence, 4),
        source=SourceOut.model_validate(claim.source), supersedes_id=claim.supersedes_id,
        superseded_by_id=claim.superseded_by_id, refines_id=claim.refines_id,
    )


def decision_out(log: DecisionLog) -> DecisionOut:
    return DecisionOut.model_validate(log)


def ingest_result_out(result: IngestResult) -> IngestResultOut:
    segment = result.segment
    return IngestResultOut(
        decision=decision_out(result.decision),
        claim_id=result.claim.id if result.claim else None,
        follow_ups=[decision_out(f) for f in result.follow_ups],
        outcome=result.outcome,
        segment=SegmentOut(index=segment.index, of=segment.of, start=segment.start,
                           end=segment.end, text=segment.text) if segment else None,
        extraction_method=result.method,
    )


def ingest_response(results: list[IngestResult]) -> IngestResponse:
    """Results plus a summary of how much of the input was understood."""
    outcomes: dict[str, int] = {}
    for result in results:
        outcomes[result.outcome] = outcomes.get(result.outcome, 0) + 1
    # Results from one segment share one SegmentRef; a batch has one set per statement.
    segments = {id(r.segment): r for r in results if r.segment is not None}
    # A negation that closed nothing stores no claim but was understood.
    failed = [r for r in segments.values() if r.decision.action == Action.UNPARSED.value]
    understood = len(segments) - len(failed)
    extraction = "complete" if not failed else "partial" if understood else "failed"
    return IngestResponse(
        results=[ingest_result_out(r) for r in results],
        summary=IngestSummary(
            segments=len(segments), understood=understood, not_understood=len(failed),
            partial=bool(failed) and understood > 0, extraction=extraction, outcomes=outcomes,
            retry_decision_ids=[r.decision.id for r in failed]),
    )


def conflict_out(session: Session, conflict: Conflict) -> ConflictOut:
    return ConflictOut(
        id=conflict.id, status=conflict.status,
        claim_a=claim_out(session.get(Claim, conflict.claim_a_id)),
        claim_b=claim_out(session.get(Claim, conflict.claim_b_id)),
        prior_status_a=conflict.prior_status_a, resolution=conflict.resolution,
        note=conflict.note, detected_at=conflict.detected_at, resolved_at=conflict.resolved_at,
    )


def decisions_for_claim(session: Session, claim_id: int) -> list[DecisionLog]:
    """Every decision that created or changed a claim, oldest first."""
    logs = session.scalars(select(DecisionLog).order_by(DecisionLog.id)).all()
    return [log for log in logs
            if log.new_claim_id == claim_id or claim_id in (log.affected_claim_ids or [])]


def claim_detail(session: Session, claim: Claim) -> ClaimDetail:
    """A claim with its provenance, decision history, revisions and graph neighbourhood."""
    evidence = [
        EvidenceOut(source=SourceOut.model_validate(e.source), raw_text=e.raw_text,
                    extraction_confidence=e.extraction_confidence, event_time=e.event_time,
                    recorded_at=e.recorded_at, source_ref=e.source_ref)
        for e in sorted(claim.evidence, key=lambda e: e.id)
    ]
    revisions = session.scalars(
        select(ClaimRevision).where(ClaimRevision.claim_id == claim.id)
        .order_by(ClaimRevision.id)).all()
    edges = session.scalars(select(Edge).where(or_(
        (Edge.src_kind == "claim") & (Edge.src_id == claim.id),
        (Edge.dst_kind == "claim") & (Edge.dst_id == claim.id),
    )).order_by(Edge.id)).all()
    dependencies = [
        DependencyOut(on_entity=session.get(Entity, d.on_entity_id).canonical_name,
                      on_predicate=d.on_predicate, operator=d.operator, value=d.value)
        for d in session.scalars(
            select(Dependency).where(Dependency.claim_id == claim.id).order_by(Dependency.id))
    ]
    graph = graph_store.build_graph(session)
    return ClaimDetail(
        claim=claim_out(claim), evidence=evidence,
        decisions=[decision_out(log) for log in decisions_for_claim(session, claim.id)],
        revisions=[RevisionOut.model_validate(r) for r in revisions],
        edges=[EdgeOut.model_validate(e) for e in edges],
        dependencies=dependencies,
        dependents=graph_store.dependents(graph, claim.id),
        lineage=graph_store.lineage(graph, claim.id),
    )
