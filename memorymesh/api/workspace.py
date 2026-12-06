"""Workspaces: the real memory, and a separate in-memory memory for the demo.

Every request uses the real workspace unless it sends the header
`X-MemoryMesh-Workspace: demo`. No header always means the real workspace; the
demo is never the default.

The demo routes (`/demo/run`, `/demo/reset`) only ever touch the demo workspace,
whatever header they get. So loading or clearing the demo can never delete real
data or change the real clock. The demo workspace lives in memory and is lost when
the server stops.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field

from sqlalchemy import Engine
from sqlalchemy.orm import Session, sessionmaker

from memorymesh.core.db import init_db, make_engine, make_session_factory
from memorymesh.core.timeutil import Clock

WORKSPACE_HEADER = "X-MemoryMesh-Workspace"
REAL = "real"
DEMO = "demo"


@dataclass
class Workspace:
    """One database with its own clock and its own write lock."""

    name: str
    engine: Engine
    clock: Clock
    session_factory: sessionmaker[Session] = field(init=False)
    # One writer at a time per workspace: ingestion and conflict resolution read a
    # slot, decide and write, so two concurrent requests could otherwise interleave
    # (see ARCHITECTURE.md). This serialises writers within one process.
    write_lock: threading.Lock = field(init=False, default_factory=threading.Lock)

    def __post_init__(self) -> None:
        self.session_factory = make_session_factory(self.engine)


def demo_workspace(clock: Clock) -> Workspace:
    """A fresh, empty in-memory workspace for the demo scenario."""
    engine = make_engine("sqlite://")
    init_db(engine)
    return Workspace(DEMO, engine, clock)
