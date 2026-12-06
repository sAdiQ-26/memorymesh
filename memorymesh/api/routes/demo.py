"""Load or clear the demo scenario."""

from __future__ import annotations

from fastapi import APIRouter, Request

from memorymesh.core.db import reset_db
from memorymesh.core.timeutil import Clock, FixedClock
from memorymesh.demo.run import load_scenario, run_scenario

router = APIRouter(prefix="/demo", tags=["demo"])


@router.post("/reset")
def reset(request: Request) -> dict:
    """Delete everything and go back to the real clock."""
    state = request.app.state
    with state.write_lock:
        reset_db(state.engine)
        state.clock = Clock()
    return {"status": "reset"}


@router.post("/run")
def run(request: Request) -> dict:
    """Wipe the database, replay the demo scenario and return its step-by-step report.

    The scenario always runs with the rule-based extractor so its result is
    reproducible. Afterwards the API clock is fixed at the scenario's "today"
    (see /health), so queries and time decay match the report.
    """
    state = request.app.state
    scenario = load_scenario()
    with state.write_lock:
        reset_db(state.engine)
        with state.session_factory() as session:
            report = run_scenario(session, scenario)
        state.clock = FixedClock(scenario["now"])
    return report.to_dict()
