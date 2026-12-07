"""HTTP API: every endpoint, through FastAPI's TestClient on an in-memory database."""

from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient

from memorymesh.api.main import create_app
from memorymesh.core.timeutil import FixedClock
from memorymesh.extraction.rule_based import RuleBasedExtractor

WIKI = {"name": "ops wiki", "kind": "document", "reliability": 0.8}
LOG = {"name": "deploy log", "kind": "log", "reliability": 0.9}
HR = {"name": "hr system", "kind": "api", "reliability": 0.85}
DIRECTORY = {"name": "office directory", "kind": "document", "reliability": 0.85}


@pytest.fixture()
def client(monkeypatch):
    for name in ("MEMORYMESH_EXTRACTOR", "MEMORYMESH_JUDGE", "MEMORYMESH_EMBEDDINGS"):
        monkeypatch.delenv(name, raising=False)
    app = create_app("sqlite://", clock=FixedClock("2025-09-01"))
    with TestClient(app) as client:
        yield client
    app.state.engine.dispose()


def post(client, text, source, when, **extra):
    body = {"text": text, "source": source, "event_time": when, "recorded_at": when, **extra}
    response = client.post("/ingest", json=body)
    assert response.status_code == 200, response.text
    return response.json()["results"]


@pytest.fixture()
def canonical(client):
    post(client, "Server A uses Python 3.10.", WIKI, "2025-01-15T00:00:00")
    post(client, "Server A migrated to Python 3.12.", LOG, "2025-06-01T00:00:00")


def test_health_reports_offline_components(client):
    body = client.get("/health").json()
    assert body["status"] == "ok" and body["extractor"] == "rule_based"
    assert body["judge"] is None
    assert body["clock"] == {"simulated": True, "now": "2025-09-01T00:00:00"}


def test_ingest_returns_the_decision(client):
    first = post(client, "Server A uses Python 3.10.", WIKI, "2025-01-15T00:00:00")
    assert first[0]["decision"]["action"] == "ADD"
    assert first[0]["claim_id"] == 1
    second = post(client, "Server A migrated to Python 3.12.", LOG, "2025-06-01T00:00:00")
    decision = second[0]["decision"]
    assert (decision["action"], decision["rule"]) == ("SUPERSEDE", "supersede_or_retroactive")
    assert decision["affected_claim_ids"] == [1]
    assert decision["reason"]


def test_ingest_accepts_timezone_aware_times(client):
    results = post(client, "Server A uses Python 3.10.", WIKI, "2025-01-15T05:30:00+05:30")
    claim = client.get(f"/claims/{results[0]['claim_id']}").json()["claim"]
    assert claim["valid_from"] == "2025-01-15T00:00:00"  # stored as naive UTC


def test_ingest_unparseable_text_is_logged_not_stored(client):
    results = post(client, "The weather is nice today!", WIKI, "2025-01-15T00:00:00")
    assert results[0]["decision"]["action"] == "UNPARSED"
    assert results[0]["claim_id"] is None
    assert client.get("/graph").json()["nodes"] == [
        n for n in client.get("/graph").json()["nodes"] if n["data"]["kind"] == "source"]


def test_ingest_validation_errors(client):
    assert client.post("/ingest", json={"text": "", "source": WIKI}).status_code == 422
    assert client.post("/ingest", json={"text": "x"}).status_code == 422
    bad = {"text": "x", "source": {"name": "s", "kind": "telepathy"}}
    assert client.post("/ingest", json=bad).status_code == 422


def test_ingest_with_explicit_dependency_and_context(client):
    post(client, "Server A uses Python 3.10.", WIKI, "2025-01-15T00:00:00")
    results = post(client, "Server A supports old-lib.", WIKI, "2025-02-01T00:00:00",
                   context={"environment": "Staging"},
                   depends_on=[{"predicate": "uses_python_version", "operator": "<=",
                                "value": "3.11"}])
    detail = client.get(f"/claims/{results[0]['claim_id']}").json()
    assert detail["claim"]["context"] == {"environment": "staging"}
    assert detail["dependencies"] == [{"on_entity": "Server A",
                                       "on_predicate": "uses_python_version",
                                       "operator": "<=", "value": "3.11"}]
    upgrade = post(client, "Server A migrated to Python 3.12.", LOG, "2025-06-01T00:00:00")
    assert [f["action"] for f in upgrade[0]["follow_ups"]] == ["MARK_STALE"]
    assert client.get(f"/claims/{results[0]['claim_id']}").json()["claim"]["is_stale"] is True


def test_batch_ingest_is_ordered_and_atomic(client):
    items = [
        {"text": "Server A uses Python 3.10.", "source": WIKI,
         "event_time": "2025-01-15T00:00:00", "recorded_at": "2025-01-15T00:00:00"},
        {"text": "Server A migrated to Python 3.12.", "source": LOG,
         "event_time": "2025-06-01T00:00:00", "recorded_at": "2025-06-01T00:00:00"},
    ]
    response = client.post("/ingest/batch", json={"items": items})
    assert [r["decision"]["action"] for r in response.json()["results"]] == ["ADD", "SUPERSEDE"]

    # An invalid dependency operator in the second item rolls back the first as well.
    bad = [
        {"text": "Server B uses Python 3.11.", "source": WIKI},
        {"text": "Alice's office is in Berlin.", "source": HR,
         "depends_on": [{"predicate": "uses_python_version", "operator": "~=", "value": "3"}]},
    ]
    assert client.post("/ingest/batch", json={"items": bad}).status_code == 422
    assert client.get("/query", params={"subject": "Server B"}).json()["answers"] == []
    assert len(client.get("/decisions").json()) == 2


def test_query_structured_current_and_as_of(client, canonical):
    params = {"subject": "Server A", "predicate": "uses_python_version"}
    now = client.get("/query", params=params).json()["answers"][0]
    assert now["answer"]["value"] == "3.12" and now["answer"]["status"] == "active"
    assert now["answer"]["sources"][0]["name"] == "deploy log"

    march = client.get("/query", params={**params, "as_of_valid_time": "2025-03-01"})
    assert march.json()["answers"][0]["answer"]["value"] == "3.10"

    # A date-only record time means the end of that day.
    upgrade_day = client.get("/query", params={**params, "as_of_record_time": "2025-06-01"})
    assert upgrade_day.json()["answers"][0]["answer"]["value"] == "3.12"
    day_before = client.get("/query", params={**params, "as_of_record_time": "2025-05-31"})
    answer = day_before.json()["answers"][0]["answer"]
    assert (answer["value"], answer["status"], answer["valid_to"]) == ("3.10", "active", None)


def test_query_natural_language(client, canonical):
    response = client.get("/query", params={
        "q": "What did the system believe on May 1 about Server A's Python version?"}).json()
    assert response["parsed"]["predicate"] == "uses_python_version"
    assert response["parsed"]["as_of_record_time"] == "2025-05-01T23:59:59"
    assert response["answers"][0]["answer"]["value"] == "3.10"
    history = client.get("/query", params={
        "q": "Show the history of Server A's Python version"}).json()
    assert [h["value"] for h in history["history"]] == ["3.10", "3.12"]


def test_query_without_predicate_returns_profile(client, canonical):
    post(client, "Server A supports requests.", WIKI, "2025-02-01T00:00:00")
    answers = client.get("/query", params={"subject": "Server A"}).json()["answers"]
    assert {a["predicate"] for a in answers} == {"uses_python_version", "supports_library"}


def test_query_scoped_by_context_parameter(client):
    post(client, "Orders DB runs Postgres 16 in staging.", LOG, "2025-03-01T00:00:00")
    post(client, "Orders DB runs Postgres 14 in production.", LOG, "2025-03-01T00:00:00")
    params = {"subject": "Orders DB", "predicate": "uses_postgres_version"}
    staging = client.get("/query", params={**params, "context": "environment=staging"})
    assert staging.json()["answers"][0]["answer"]["value"] == "16"
    production = client.get("/query", params={**params, "context": "environment=production"})
    assert production.json()["answers"][0]["answer"]["value"] == "14"


def test_query_bad_requests(client):
    assert client.get("/query").status_code == 400
    params = {"subject": "Server A", "predicate": "uses_python_version"}
    assert client.get("/query", params={**params, "as_of_valid_time": "soon"}).status_code == 400
    assert client.get("/query", params={**params, "context": "staging"}).status_code == 400


def test_claim_detail_has_provenance_decisions_and_revisions(client, canonical):
    post(client, "server-a is running Py 3.12", {"name": "monitoring agent", "kind": "api",
                                                 "reliability": 0.85}, "2025-06-05T00:00:00")
    old = client.get("/claims/1").json()
    assert old["claim"]["status"] == "superseded"
    assert old["claim"]["valid_to"] == "2025-06-01T00:00:00"
    assert old["claim"]["superseded_by_id"] == 2
    assert [d["action"] for d in old["decisions"]] == ["ADD", "SUPERSEDE"]
    assert [r["status"] for r in old["revisions"]] == ["active", "superseded"]
    assert old["lineage"] == [1, 2]

    new = client.get("/claims/2").json()
    assert [e["source"]["name"] for e in new["evidence"]] == ["deploy log", "monitoring agent"]
    assert [d["action"] for d in new["decisions"]] == ["SUPERSEDE", "CORROBORATE"]
    assert {e["type"] for e in new["edges"]} >= {"SUPERSEDES", "SUPPORTS", "ABOUT"}
    assert client.get("/claims/999").status_code == 404


def test_entities_upsert_list_and_timeline(client, canonical):
    created = client.post("/entities", json={"name": "Server A", "type": "system",
                                             "aliases": ["srv-a"],
                                             "exists_from": "2024-06-01T00:00:00"}).json()
    assert created["id"] == 1 and created["aliases"] == ["srv-a"]
    assert [e["canonical_name"] for e in client.get("/entities").json()] == ["Server A"]

    timeline = client.get("/entities/1/timeline").json()
    assert timeline["entity"]["exists_from"] == "2024-06-01T00:00:00"
    assert [(t["value"], t["status"]) for t in timeline["timeline"]] == [
        ("3.10", "superseded"), ("3.12", "active")]
    filtered = client.get("/entities/1/timeline", params={"predicate": "office_location"})
    assert filtered.json()["timeline"] == []
    assert client.get("/entities/42/timeline").status_code == 404


def test_conflicts_list_and_resolve(client):
    post(client, "Alice's office is in Berlin.", HR, "2025-02-01T00:00:00")
    second = post(client, "Alice's office is in Munich.", DIRECTORY, "2025-02-01T00:00:00")
    assert second[0]["decision"]["action"] == "CONTRADICT"

    conflicts = client.get("/conflicts").json()
    assert len(conflicts) == 1
    conflict = conflicts[0]
    assert (conflict["claim_a"]["value"], conflict["claim_b"]["value"]) == ("Berlin", "Munich")
    assert conflict["claim_a"]["status"] == conflict["claim_b"]["status"] == "contested"

    assert client.post(f"/conflicts/{conflict['id']}/resolve",
                       json={"resolution": "coin_flip"}).status_code == 422
    resolved = client.post(f"/conflicts/{conflict['id']}/resolve",
                           json={"resolution": "keep_a", "note": "confirmed with HR"})
    body = resolved.json()
    assert body["decision"]["action"] == "RESOLVE" and "confirmed with HR" in body["decision"]["reason"]
    assert body["conflict"]["status"] == "resolved"
    assert body["conflict"]["claim_a"]["status"] == "active"
    assert body["conflict"]["claim_b"]["status"] == "retracted"  # kept, not deleted
    assert body["conflict"]["claim_a"]["confidence"] > conflict["claim_a"]["confidence"]

    assert client.get("/conflicts").json() == []
    assert len(client.get("/conflicts", params={"status": "all"}).json()) == 1
    again = client.post(f"/conflicts/{conflict['id']}/resolve", json={"resolution": "keep_a"})
    assert again.status_code == 409
    assert client.post("/conflicts/99/resolve", json={"resolution": "keep_a"}).status_code == 404


def test_graph_export(client, canonical):
    graph = client.get("/graph").json()
    kinds = [n["data"]["kind"] for n in graph["nodes"]]
    assert kinds.count("entity") == 1 and kinds.count("claim") == 2 and kinds.count("source") == 2
    claims = {n["data"]["ref"]: n["data"] for n in graph["nodes"] if n["data"]["kind"] == "claim"}
    assert claims[1]["display_status"] == "superseded" and claims[2]["display_status"] == "active"
    edges = {(e["data"]["source"], e["data"]["type"], e["data"]["target"])
             for e in graph["edges"]}
    assert ("claim:2", "SUPERSEDES", "claim:1") in edges
    assert ("claim:1", "ABOUT", "entity:1") in edges
    assert ("source:1", "SUPPORTS", "claim:1") in edges


def test_decisions_log_newest_first_and_by_claim(client, canonical):
    logs = client.get("/decisions").json()
    assert [d["action"] for d in logs] == ["SUPERSEDE", "ADD"]
    assert len(client.get("/decisions", params={"limit": 1}).json()) == 1
    for_claim = client.get("/decisions", params={"claim_id": 2}).json()
    assert [d["action"] for d in for_claim] == ["SUPERSEDE"]


def test_rules_and_predicates_are_introspectable(client):
    rules = client.get("/rules").json()
    assert rules[0]["order"] == 1 and rules[-1]["name"] == "add_new"
    assert all(rule["summary"] for rule in rules)
    names = {p["name"] for p in client.get("/predicates").json()}
    assert {"uses_python_version", "office_location", "works_in"} <= names


DEMO = {"X-MemoryMesh-Workspace": "demo"}


def test_demo_run_and_reset(client):
    # Until v2 this test expected /demo/run to wipe the real database ("Server Z" gone).
    # Correct behaviour: the demo runs in its own workspace and real data is kept.
    post(client, "Server Z uses Python 3.8.", WIKI, "2025-01-15T00:00:00")
    report = client.post("/demo/run").json()
    assert report["passed"] is True and report["checks_passed"] == report["checks_total"] > 0
    demo_names = [e["canonical_name"] for e in client.get("/entities", headers=DEMO).json()]
    assert "Server A" in demo_names and "Server Z" not in demo_names  # demo starts empty
    real_names = [e["canonical_name"] for e in client.get("/entities").json()]
    assert real_names == ["Server Z"]                                 # real data kept
    health = client.get("/health", headers=DEMO).json()
    assert health["workspace"] == "demo" and health["clock"]["simulated"] is True
    answer = client.get("/query", params={"q": "What Python version does Server A use?"},
                        headers=DEMO).json()
    assert answer["answers"][0]["answer"]["value"] == "3.12"

    assert client.post("/demo/reset").json() == {"status": "reset", "workspace": "demo"}
    assert client.get("/graph", headers=DEMO).json() == {"nodes": [], "edges": []}
    assert client.get("/decisions", headers=DEMO).json() == []
    assert [e["canonical_name"] for e in client.get("/entities").json()] == ["Server Z"]


def test_ui_is_served(client):
    page = client.get("/")
    assert page.status_code == 200 and "MemoryMesh" in page.text
    script = client.get("/ui/app.js")
    assert script.status_code == 200 and "/graph" in script.text


# --- concurrency and opt-in policies ---------------------------------------------------

class SlowExtractor(RuleBasedExtractor):
    """Widens the window between reading a slot and writing to it."""

    def extract(self, text, reference_time=None):
        time.sleep(0.05)
        return super().extract(text, reference_time)


def test_concurrent_ingests_are_serialised(tmp_path, monkeypatch):
    """Without the write lock two requests both create "Server A" (IntegrityError, 500)."""
    for name in ("MEMORYMESH_EXTRACTOR", "MEMORYMESH_JUDGE", "MEMORYMESH_EMBEDDINGS"):
        monkeypatch.delenv(name, raising=False)
    app = create_app(f"sqlite:///{tmp_path / 'concurrent.db'}", clock=FixedClock("2025-09-01"))
    app.state.extractor = SlowExtractor()
    sources = [{"name": f"collector {i}", "kind": "log"} for i in range(8)]
    with TestClient(app) as client:
        for i, source in enumerate(sources):   # sources exist, so no early write serialises
            post(client, f"Box {i} uses Python 3.9", source, "2025-01-01")

        def send(source):
            body = {"text": "Server A uses Python 3.10", "source": source,
                    "event_time": "2025-01-15", "recorded_at": "2025-01-15"}
            return client.post("/ingest", json=body).json()["results"][0]["decision"]["action"]

        with ThreadPoolExecutor(max_workers=8) as pool:
            actions = list(pool.map(send, sources))
        entities = [e["canonical_name"] for e in client.get("/entities").json()]
    app.state.engine.dispose()
    assert sorted(actions) == ["ADD"] + ["CORROBORATE"] * 7
    assert entities.count("Server A") == 1


def test_auto_resolution_is_enabled_by_environment(monkeypatch):
    monkeypatch.setenv("MEMORYMESH_AUTO_RESOLVE", "1")
    app = create_app("sqlite://", clock=FixedClock("2025-09-01"))
    with TestClient(app) as client:
        post(client, "Alice's office is in Berlin", HR, "2025-02-01")
        for source in (DIRECTORY, WIKI, LOG):
            post(client, "Alice's office is in Munich", source, "2025-02-01")
        assert client.get("/conflicts").json() == []
        resolved = client.get("/conflicts", params={"status": "resolved"}).json()
        decisions = client.get("/decisions").json()
    app.state.engine.dispose()
    assert len(resolved) == 1
    assert any(d["rule"] == "resolve_dominant_evidence" for d in decisions)


def test_recheck_dependencies_endpoint(client):
    post(client, "Server A uses Python 3.11.", WIKI, "2025-01-15")
    post(client, "Server A supports legacy-auth-lib (requires Python <= 3.11).", WIKI,
         "2025-02-01")
    body = {"text": "Server A migrated to Python 3.12.", "source": LOG,
            "event_time": "2025-06-01", "recorded_at": "2025-05-10"}
    assert client.post("/ingest", json=body).status_code == 200
    changes = client.post("/dependencies/recheck").json()     # API clock: 2025-09-01
    assert [c["action"] for c in changes] == ["MARK_STALE"]
    assert client.post("/dependencies/recheck").json() == []


def test_query_abstains_with_a_reason_instead_of_guessing(client, canonical):
    response = client.get("/query", params={"q": "Who won the World Cup?"})
    assert response.status_code == 200
    body = response.json()
    assert body["abstained"] is True and body["answers"] == []
    assert body["question_type"] == "search" and "below the floor" in body["abstain_reason"]
    found = client.get("/query", params={"q": "What Python version does Server A use?"}).json()
    assert found["abstained"] is False and found["question_type"] == "specific"
    evidence = found["answers"][0]["answer"]["evidence"]
    assert evidence[0]["quote"] == "Server A migrated to Python 3.12."


def test_claim_detail_shows_the_message_ref_of_each_evidence(client):
    feed = {"name": "hr feed", "kind": "api", "reliability": 0.85}
    first = post(client, "Rita lives in Pune.", {**feed, "ref": "msg-1"}, "2025-01-01T00:00:00")
    post(client, "Rita lives in Pune.", {**feed, "ref": "msg-2"}, "2025-03-01T00:00:00")
    claim = client.get(f"/claims/{first[0]['claim_id']}").json()
    assert [e["source_ref"] for e in claim["evidence"]] == ["msg-1", "msg-2"]
