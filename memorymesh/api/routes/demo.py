"""Load or clear the demo scenario, in the demo workspace only.

These routes never touch the real workspace, whatever header they receive (see
api/workspace.py). Read the demo data with the header `X-MemoryMesh-Workspace: demo`.
"""

from __future__ import annotations

from fastapi import APIRouter, Request

from memorymesh.api.workspace import DEMO
from memorymesh.core.db import reset_db
from memorymesh.core.timeutil import FixedClock
from memorymesh.demo.run import load_scenario, run_scenario

router = APIRouter(prefix="/demo", tags=["demo"])


@router.post("/reset")
def reset(request: Request) -> dict:
    """Empty the demo workspace. Real data is not affected."""
    demo = request.app.state.workspaces[DEMO]
    with demo.write_lock:
        reset_db(demo.engine)
    return {"status": "reset", "workspace": DEMO}


@router.post("/run")
def run(request: Request) -> dict:
    """Empty the demo workspace, replay the demo scenario in it and return the report.

    Real data is not affected. The scenario always runs with the rule-based extractor
    so its result is reproducible. The demo workspace's clock is fixed at the
    scenario's "today", so demo queries and time decay match the report; the real
    workspace keeps its own clock.
    """
    demo = request.app.state.workspaces[DEMO]
    scenario = load_scenario()
    with demo.write_lock:
        reset_db(demo.engine)
        with demo.session_factory() as session:
            report = run_scenario(session, scenario)
        demo.clock = FixedClock(scenario["now"])
    return report.to_dict()
