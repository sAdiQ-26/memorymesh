"""FastAPI dependencies. Shared components live on `app.state` (see api/main.py)."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import datetime, timedelta

from fastapi import Depends, HTTPException, Request
from sqlalchemy.orm import Session

from memorymesh.core.timeutil import to_naive_utc
from memorymesh.engine.pipeline import IngestionPipeline
from memorymesh.retrieval.query import QueryService


def get_session(request: Request) -> Iterator[Session]:
    session = request.app.state.session_factory()
    try:
        yield session
    finally:
        session.close()


def get_pipeline(request: Request, session: Session = Depends(get_session)) -> IngestionPipeline:
    state = request.app.state
    return IngestionPipeline(session, extractor=state.extractor, judge=state.judge,
                             clock=state.clock, embedder=state.embedder,
                             auto_resolve=getattr(state, "auto_resolve", False))


def get_write_lock(request: Request):
    """The process-wide lock that every write path holds until it has committed."""
    return request.app.state.write_lock


def get_query(request: Request, session: Session = Depends(get_session)) -> QueryService:
    state = request.app.state
    return QueryService(session, clock=state.clock, embedder=state.embedder)


def parse_context(raw: str | None) -> dict[str, str]:
    """Parse a scope given as "environment=staging,region=eu"."""
    scope: dict[str, str] = {}
    for part in (raw or "").split(","):
        if not part.strip():
            continue
        key, sep, value = part.partition("=")
        if not sep or not key.strip() or not value.strip():
            raise HTTPException(400, f"context must look like 'key=value,key=value', got '{raw}'")
        scope[key.strip().lower()] = value.strip().lower()
    return scope


def parse_time(raw: str | None, name: str, end_of_day: bool = False) -> datetime | None:
    """Parse an ISO date or datetime query parameter.

    With `end_of_day`, a date without a time means the end of that day, so
    "as_of_record_time=2025-05-01" includes what was recorded on May 1.
    """
    if not raw:
        return None
    try:
        value = to_naive_utc(raw.strip())
    except ValueError:
        raise HTTPException(400, f"{name} must be an ISO date or datetime, got '{raw}'")
    if end_of_day and len(raw.strip()) == 10:
        value = value + timedelta(days=1) - timedelta(seconds=1)
    return value
