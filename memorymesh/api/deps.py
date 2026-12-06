"""FastAPI dependencies. Shared components live on `app.state` (see api/main.py)."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import datetime, timedelta

from fastapi import Depends, HTTPException, Request
from sqlalchemy.orm import Session

from memorymesh.api.workspace import REAL, WORKSPACE_HEADER, Workspace
from memorymesh.core.timeutil import to_naive_utc
from memorymesh.engine.pipeline import IngestionPipeline
from memorymesh.retrieval.query import QueryService


def get_workspace(request: Request) -> Workspace:
    """The workspace named by the X-MemoryMesh-Workspace header. No header: the real one."""
    workspaces = request.app.state.workspaces
    name = (request.headers.get(WORKSPACE_HEADER) or REAL).strip().lower()
    if name not in workspaces:
        raise HTTPException(400, f"{WORKSPACE_HEADER} must be one of "
                                 f"{', '.join(sorted(workspaces))}; got '{name}'")
    return workspaces[name]


def get_session(workspace: Workspace = Depends(get_workspace)) -> Iterator[Session]:
    session = workspace.session_factory()
    try:
        yield session
    finally:
        session.close()


def get_pipeline(request: Request, workspace: Workspace = Depends(get_workspace),
                 session: Session = Depends(get_session)) -> IngestionPipeline:
    state = request.app.state
    return IngestionPipeline(session, extractor=state.extractor, judge=state.judge,
                             clock=workspace.clock, embedder=state.embedder,
                             auto_resolve=getattr(state, "auto_resolve", False))


def get_write_lock(workspace: Workspace = Depends(get_workspace)):
    """The workspace's lock, which every write path holds until it has committed."""
    return workspace.write_lock


def get_query(request: Request, workspace: Workspace = Depends(get_workspace),
              session: Session = Depends(get_session)) -> QueryService:
    return QueryService(session, clock=workspace.clock, embedder=request.app.state.embedder)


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
