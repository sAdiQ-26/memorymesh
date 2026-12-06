"""Graph export, audit log and introspection."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from memorymesh import __version__
from memorymesh.api import serializers
from memorymesh.api.deps import get_session, get_workspace
from memorymesh.api.workspace import Workspace
from memorymesh.core.models import DecisionLog
from memorymesh.core.predicates import REGISTRY
from memorymesh.core.schemas import DecisionOut
from memorymesh.core.timeutil import FixedClock
from memorymesh.engine.conflict import ConflictEngine
from memorymesh.graph import graph_store

router = APIRouter(tags=["graph and audit"])


@router.get("/graph")
def graph(session: Session = Depends(get_session)) -> dict:
    """The whole memory graph as Cytoscape.js elements (nodes and edges)."""
    return graph_store.to_cytoscape(graph_store.build_graph(session))


@router.get("/decisions", response_model=list[DecisionOut])
def decisions(limit: int = Query(200, ge=1, le=1000), claim_id: int | None = None,
              session: Session = Depends(get_session)):
    """The audit log, newest first. `claim_id` narrows it to one claim's history."""
    if claim_id is not None:
        logs = list(reversed(serializers.decisions_for_claim(session, claim_id)))
    else:
        logs = session.scalars(select(DecisionLog).order_by(DecisionLog.id.desc()).limit(limit))
    return list(logs)[:limit]


@router.get("/rules")
def rules() -> list[dict]:
    """The conflict rules in the order they are tried."""
    return ConflictEngine().describe()


@router.get("/predicates")
def predicates() -> list[dict]:
    """The predicate registry: what the system knows about each kind of fact."""
    return [
        {"name": s.name, "cardinality": s.cardinality.value, "time_varying": s.time_varying,
         "half_life_days": s.half_life_days, "value_type": s.value_type.value,
         "description": s.description}
        for s in REGISTRY.specs()
    ]


@router.get("/health")
def health(request: Request, workspace: Workspace = Depends(get_workspace)) -> dict:
    """Runtime info for the workspace this request uses (the real one unless the
    X-MemoryMesh-Workspace header says demo)."""
    state = request.app.state
    return {
        "status": "ok", "version": __version__, "workspace": workspace.name,
        "extractor": getattr(state.extractor, "name", type(state.extractor).__name__),
        "judge": type(state.judge).__name__ if state.judge else None,
        "clock": {"simulated": isinstance(workspace.clock, FixedClock),
                  "now": workspace.clock.now().isoformat()},
    }
