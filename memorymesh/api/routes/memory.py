"""Ingestion, queries, claims and entities."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from memorymesh.api import serializers
from memorymesh.api.deps import (
    get_pipeline, get_query, get_session, get_write_lock, parse_context, parse_time,
)
from memorymesh.core.models import Claim, Entity
from memorymesh.core.schemas import (
    BatchIngestRequest, ClaimDetail, DecisionOut, EntityIn, EntityOut, IngestRequest,
    IngestResponse, QueryResponse, RetryRequest, TimelineResponse,
)
from memorymesh.engine.pipeline import IngestionPipeline, SourceInput
from memorymesh.extraction.base import DependencyCondition
from memorymesh.retrieval.query import QueryService

router = APIRouter(tags=["memory"])


def _ingest(pipeline: IngestionPipeline, item: IngestRequest):
    source = SourceInput(name=item.source.name, kind=item.source.kind.value,
                         reliability=item.source.reliability, ref=item.source.ref,
                         timestamp=item.source.timestamp)
    conditions = [DependencyCondition(predicate=d.predicate, operator=d.operator, value=d.value,
                                      entity=d.entity) for d in item.depends_on]
    return pipeline.ingest(
        item.text, source, event_time=item.event_time, valid_to=item.valid_to,
        recorded_at=item.recorded_at, context=item.context, depends_on=conditions, commit=False)


def _ingest_all(pipeline: IngestionPipeline, items: list[IngestRequest],
                lock) -> IngestResponse:
    """Ingest in order inside one transaction: either every item is stored or none.

    The write lock is held from the first read of the slot until the commit.
    """
    with lock:
        try:
            results = [result for item in items for result in _ingest(pipeline, item)]
            pipeline.session.commit()
        except ValueError as error:
            pipeline.session.rollback()
            raise HTTPException(422, str(error))
        except Exception:
            pipeline.session.rollback()
            raise
    return serializers.ingest_response(results)


@router.post("/ingest", response_model=IngestResponse)
def ingest(body: IngestRequest, pipeline: IngestionPipeline = Depends(get_pipeline),
           lock=Depends(get_write_lock)):
    """Ingest one statement. Returns the decision taken for each claim found in it."""
    return _ingest_all(pipeline, [body], lock)


@router.post("/ingest/batch", response_model=IngestResponse)
def ingest_batch(body: BatchIngestRequest, pipeline: IngestionPipeline = Depends(get_pipeline),
                 lock=Depends(get_write_lock)):
    """Ingest several statements in the order given, as one transaction."""
    return _ingest_all(pipeline, body.items, lock)


@router.post("/ingest/retry/{decision_id}", response_model=IngestResponse)
def retry_unparsed(decision_id: int, body: RetryRequest | None = None,
                   pipeline: IngestionPipeline = Depends(get_pipeline),
                   lock=Depends(get_write_lock)):
    """Ingest an UNPARSED segment again, as it was or with edited `text`.

    The original decision row is kept; the new rows say which row they retry.
    """
    body = body or RetryRequest()
    with lock:
        try:
            results = pipeline.retry_unparsed(decision_id, body.text, body.event_time,
                                              commit=False, recorded_at=body.recorded_at,
                                              context=body.context)
            pipeline.session.commit()
        except LookupError as error:
            pipeline.session.rollback()
            raise HTTPException(404, str(error))
        except ValueError as error:
            pipeline.session.rollback()
            raise HTTPException(409, str(error))
        except Exception:
            pipeline.session.rollback()
            raise
    return serializers.ingest_response(results)


@router.post("/dependencies/recheck", response_model=list[DecisionOut])
def recheck_dependencies(pipeline: IngestionPipeline = Depends(get_pipeline),
                         lock=Depends(get_write_lock)):
    """Re-check every dependency against the values valid now.

    Needed only for changes dated in the future when they were recorded; every
    ingestion also runs this check first. Returns the staleness changes made.
    """
    with lock:
        logs = pipeline.recheck_dependencies()
    return [serializers.decision_out(log) for log in logs]


@router.get("/query", response_model=QueryResponse)
def query(
    q: str | None = None,
    subject: str | None = None,
    predicate: str | None = None,
    context: str | None = None,
    as_of_valid_time: str | None = None,
    as_of_record_time: str | None = None,
    service: QueryService = Depends(get_query),
):
    """Ask in natural language (`q`) or with structured parameters (`subject`, ...).

    `context` looks like "environment=staging". Times are ISO dates or datetimes.
    Without `predicate`, every predicate known for the subject is answered.
    """
    if q:
        return service.ask(q)
    if not subject:
        raise HTTPException(400, "give either q (a question) or subject")
    scope = parse_context(context)
    valid_time = parse_time(as_of_valid_time, "as_of_valid_time")
    record_time = parse_time(as_of_record_time, "as_of_record_time", end_of_day=True)
    if predicate:
        answers = [service.get(subject, predicate, scope, valid_time, record_time)]
    else:
        answers = service.profile(subject, scope, valid_time, record_time)
    return QueryResponse(answers=answers)


@router.get("/claims/{claim_id}", response_model=ClaimDetail)
def get_claim(claim_id: int, session: Session = Depends(get_session)):
    """One claim with its provenance, decision history, revisions and dependencies."""
    claim = session.get(Claim, claim_id)
    if claim is None:
        raise HTTPException(404, f"claim {claim_id} not found")
    return serializers.claim_detail(session, claim)


@router.get("/entities", response_model=list[EntityOut])
def list_entities(session: Session = Depends(get_session)):
    return session.scalars(select(Entity).order_by(Entity.id)).all()


@router.post("/entities", response_model=EntityOut)
def upsert_entity(body: EntityIn, pipeline: IngestionPipeline = Depends(get_pipeline),
                  lock=Depends(get_write_lock)):
    """Declare an entity up front: its aliases and the date it came into existence."""
    with lock:
        entity = pipeline.entities.upsert(body.name, body.type, body.aliases, body.exists_from)
        pipeline.session.commit()
    return entity


@router.get("/entities/{entity_id}/timeline", response_model=TimelineResponse)
def entity_timeline(
    entity_id: int,
    predicate: str | None = None,
    context: str | None = None,
    session: Session = Depends(get_session),
    service: QueryService = Depends(get_query),
):
    """Every claim ever recorded about an entity, including superseded and rejected ones."""
    entity = session.get(Entity, entity_id)
    if entity is None:
        raise HTTPException(404, f"entity {entity_id} not found")
    timeline = service.history(entity.canonical_name, predicate, parse_context(context))
    return TimelineResponse(entity=EntityOut.model_validate(entity), timeline=timeline)
