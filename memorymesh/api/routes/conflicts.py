"""Listing and resolving contradictions."""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from memorymesh.api import serializers
from memorymesh.api.deps import get_pipeline, get_session, get_write_lock
from memorymesh.core.models import Conflict
from memorymesh.core.schemas import ConflictOut, ResolveRequest, ResolveResponse
from memorymesh.engine.pipeline import IngestionPipeline

router = APIRouter(tags=["conflicts"])


@router.get("/conflicts", response_model=list[ConflictOut])
def list_conflicts(status: Literal["open", "resolved", "all"] = "open",
                   session: Session = Depends(get_session)):
    query = select(Conflict).order_by(Conflict.id)
    if status != "all":
        query = query.where(Conflict.status == status)
    return [serializers.conflict_out(session, c) for c in session.scalars(query)]


@router.post("/conflicts/{conflict_id}/resolve", response_model=ResolveResponse)
def resolve_conflict(conflict_id: int, body: ResolveRequest,
                     pipeline: IngestionPipeline = Depends(get_pipeline),
                     lock=Depends(get_write_lock)):
    """Settle a conflict by hand: keep_a (existing claim), keep_b (incoming) or keep_both."""
    with lock:
        try:
            log = pipeline.resolve_conflict(conflict_id, body.resolution, body.note)
        except LookupError as error:
            raise HTTPException(404, str(error))
        except ValueError as error:
            raise HTTPException(409, str(error))
    conflict = pipeline.session.get(Conflict, conflict_id)
    return ResolveResponse(decision=serializers.decision_out(log),
                           conflict=serializers.conflict_out(pipeline.session, conflict))
