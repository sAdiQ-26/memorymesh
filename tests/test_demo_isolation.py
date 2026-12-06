"""The demo runs in its own in-memory workspace and never touches real data or the real clock.

Requests use the real workspace unless they send `X-MemoryMesh-Workspace: demo`.
The real workspace here is a SQLite file, as in normal use.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from memorymesh.api.main import create_app
from memorymesh.core.db import make_engine
from memorymesh.core.models import Claim, ClaimRevision, DecisionLog
from memorymesh.core.timeutil import Clock, FixedClock

DEMO = {"X-MemoryMesh-Workspace": "demo"}
WIKI = {"name": "ops wiki", "kind": "document", "reliability": 0.8}
LOG = {"name": "deploy log", "kind": "log", "reliability": 0.9}
HR = {"name": "hr system", "kind": "api", "reliability": 0.85}
DIRECTORY = {"name": "office directory", "kind": "document", "reliability": 0.85}


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    for name in ("MEMORYMESH_EXTRACTOR", "MEMORYMESH_JUDGE", "MEMORYMESH_EMBEDDINGS",
                 "MEMORYMESH_AUTO_RESOLVE"):
        monkeypatch.delenv(name, raising=False)


def post(client, text, source, when=None, headers=None):
    body = {"text": text, "source": source}
    if when:
        body.update(event_time=when, recorded_at=when)
    response = client.post("/ingest", json=body, headers=headers)
    assert response.status_code == 200, response.text
    return response.json()["results"]


def seed_real(client):
    post(client, "Server A uses Python 3.10.", WIKI, "2025-01-15T00:00:00")
    post(client, "Server A supports legacy-auth-lib (requires Python <= 3.11).", WIKI,
         "2025-02-01T00:00:00")
    post(client, "Server A migrated to Python 3.12.", LOG, "2025-06-01T00:00:00")
    post(client, "Alice's office is in Berlin.", HR, "2025-06-20T00:00:00")
    post(client, "Alice's office is in Munich.", DIRECTORY, "2025-06-20T00:00:00")


def real_state(client) -> dict:
    """Everything the real workspace exposes, read without a header."""
    return {
        "graph": client.get("/graph").json(),
        "decisions": client.get("/decisions").json(),
        "entities": client.get("/entities").json(),
        "conflicts": client.get("/conflicts", params={"status": "all"}).json(),
        "python": client.get("/query", params={"subject": "Server A",
                                               "predicate": "uses_python_version"}).json(),
        "health": client.get("/health").json(),
    }


def counts(db_url: str) -> tuple[int, int, int]:
    engine = make_engine(db_url)
    try:
        with engine.connect() as conn:
            return tuple(conn.scalar(select(func.count()).select_from(table))
                         for table in (Claim, DecisionLog, ClaimRevision))
    finally:
        engine.dispose()


def test_real_data_survives_every_demo_endpoint(tmp_path):
    db_url = f"sqlite:///{tmp_path / 'real.db'}"
    app = create_app(db_url, clock=FixedClock("2026-12-07"))
    with TestClient(app) as client:
        seed_real(client)
        before = real_state(client)
        on_disk_before = counts(db_url)
        assert on_disk_before[0] > 0 and before["conflicts"]

        # The demo routes, with and without the header.
        assert client.post("/demo/run").json()["passed"] is True
        assert client.post("/demo/run", headers=DEMO).json()["passed"] is True
        # Every write route, sent to the demo workspace.
        post(client, "Server Q uses Python 3.11.", WIKI, headers=DEMO)
        batch = {"items": [{"text": "Server R uses Python 3.9.", "source": LOG}]}
        assert client.post("/ingest/batch", json=batch, headers=DEMO).status_code == 200
        entity = {"name": "Server S", "aliases": ["S"], "exists_from": "2024-01-01T00:00:00"}
        assert client.post("/entities", json=entity, headers=DEMO).status_code == 200
        assert client.post("/dependencies/recheck", headers=DEMO).status_code == 200
        demo_conflict = client.get("/conflicts", headers=DEMO).json()[0]["id"]
        resolved = client.post(f"/conflicts/{demo_conflict}/resolve",
                               json={"resolution": "keep_a"}, headers=DEMO)
        assert resolved.status_code == 200
        assert client.post("/demo/reset", headers=DEMO).status_code == 200
        assert client.post("/demo/reset").status_code == 200
        assert client.post("/demo/run").status_code == 200

        assert real_state(client) == before
    app.state.engine.dispose()
    assert counts(db_url) == on_disk_before


def test_demo_clock_never_changes_the_real_clock(tmp_path):
    app = create_app(f"sqlite:///{tmp_path / 'real.db'}", clock=FixedClock("2026-12-07"))
    with TestClient(app) as client:
        client.post("/demo/run")
        assert client.get("/health").json()["clock"]["now"] == "2026-12-07T00:00:00"
        assert client.get("/health", headers=DEMO).json()["clock"]["now"] == "2025-09-01T00:00:00"
        # A real statement without dates is recorded at the real "now", not the demo's.
        result = post(client, "Server Z uses Python 3.13.", WIKI)[0]
        assert result["decision"]["recorded_at"] == "2026-12-07T00:00:00"
    app.state.engine.dispose()


def test_real_workspace_keeps_the_wall_clock_after_a_demo(tmp_path):
    app = create_app(f"sqlite:///{tmp_path / 'real.db'}", clock=Clock())
    with TestClient(app) as client:
        client.post("/demo/run")
        real, demo = client.get("/health").json(), client.get("/health", headers=DEMO).json()
    app.state.engine.dispose()
    assert real["workspace"] == "real" and real["clock"]["simulated"] is False
    assert demo["workspace"] == "demo" and demo["clock"]["simulated"] is True


def test_no_header_means_real_and_unknown_workspace_is_rejected(tmp_path):
    app = create_app(f"sqlite:///{tmp_path / 'real.db'}", clock=FixedClock("2026-12-07"))
    with TestClient(app) as client:
        client.post("/demo/run")
        assert client.get("/entities").json() == []
        assert client.get("/entities", headers={"X-MemoryMesh-Workspace": "real"}).json() == []
        assert client.get("/entities", headers={"X-MemoryMesh-Workspace": " Demo "}).json()
        response = client.get("/entities", headers={"X-MemoryMesh-Workspace": "staging"})
        assert response.status_code == 400 and "staging" in response.json()["detail"]
    app.state.engine.dispose()


def test_writes_go_only_to_the_workspace_they_name(tmp_path):
    app = create_app(f"sqlite:///{tmp_path / 'real.db'}", clock=FixedClock("2026-12-07"))
    with TestClient(app) as client:
        post(client, "Server D uses Python 3.10.", WIKI, headers=DEMO)
        post(client, "Server E uses Python 3.11.", WIKI)
        demo = [e["canonical_name"] for e in client.get("/entities", headers=DEMO).json()]
        real = [e["canonical_name"] for e in client.get("/entities").json()]
    app.state.engine.dispose()
    assert demo == ["Server D"] and real == ["Server E"]
