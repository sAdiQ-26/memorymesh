"""FastAPI application factory.

    uvicorn memorymesh.api.main:create_app --factory --reload
    python -m memorymesh.api            # same, on 127.0.0.1:8000

There is deliberately no module-level `app`: importing this module must not
create a database file.
"""

from __future__ import annotations

import os
import threading
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from memorymesh import __version__
from memorymesh.api.routes import conflicts, demo, graph, memory
from memorymesh.core.db import init_db, make_engine, make_session_factory
from memorymesh.core.timeutil import Clock
from memorymesh.extraction import build_extractor, build_judge
from memorymesh.retrieval.embeddings import build_embedder

UI_DIR = Path(__file__).resolve().parent.parent / "ui"


def create_app(db_url: str | None = None, clock: Clock | None = None) -> FastAPI:
    """Build the app. `db_url` defaults to MEMORYMESH_DB_URL, then a local SQLite file."""
    engine = make_engine(db_url)
    init_db(engine)

    app = FastAPI(
        title="MemoryMesh", version=__version__,
        description="Conflict-aware long-term memory for AI agents. "
                    "Every answer carries its validity window, confidence and sources.",
    )
    app.state.engine = engine
    app.state.session_factory = make_session_factory(engine)
    app.state.clock = clock or Clock()
    app.state.extractor = build_extractor()
    app.state.judge = build_judge()
    app.state.embedder = build_embedder()
    # One writer at a time: ingestion and conflict resolution read a slot, decide and
    # write, so two concurrent requests could otherwise interleave (see ARCHITECTURE.md).
    # This serialises writers within one process; run a single worker process.
    app.state.write_lock = threading.Lock()
    app.state.auto_resolve = os.environ.get("MEMORYMESH_AUTO_RESOLVE", "").lower() in (
        "1", "true", "yes", "on")

    for module in (memory, conflicts, graph, demo):
        app.include_router(module.router)

    app.mount("/ui", StaticFiles(directory=UI_DIR), name="ui")

    @app.get("/", include_in_schema=False)
    def index() -> FileResponse:
        return FileResponse(UI_DIR / "index.html")

    return app
