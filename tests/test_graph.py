"""The networkx view rebuilt from the database."""

from __future__ import annotations

from memorymesh.graph import graph_store


def test_graph_has_a_node_per_entity_claim_and_source(ingest, session):
    ingest("Server A uses Python 3.10.", "wiki", "2025-01-15")
    ingest("Server A migrated to Python 3.12.", "log", "2025-06-01")
    graph = graph_store.build_graph(session)
    kinds = sorted(data["kind"] for _, data in graph.nodes(data=True))
    assert kinds == ["claim", "claim", "entity", "source", "source"]
    assert graph.nodes["claim:2"]["label"] == "uses python version: 3.12"
    assert graph.has_edge("claim:2", "claim:1", key="SUPERSEDES")
    assert graph.has_edge("claim:1", "entity:1", key="ABOUT")
    assert graph.has_edge("source:2", "claim:2", key="SUPPORTS")


def test_graph_is_rebuilt_from_the_database_each_time(ingest, session):
    ingest("Server A uses Python 3.10.", "wiki", "2025-01-15")
    before = graph_store.build_graph(session)
    ingest("Server A migrated to Python 3.12.", "log", "2025-06-01")
    after = graph_store.build_graph(session)
    assert before.number_of_nodes() == 3 and after.number_of_nodes() == 5
    assert after.nodes["claim:1"]["status"] == "superseded"


def test_lineage_follows_supersession_oldest_first(ingest, session):
    ingest("Server A uses Python 3.10.", "wiki", "2025-01-15")
    ingest("Server A migrated to Python 3.11.", "log", "2025-03-01")
    ingest("Server A migrated to Python 3.12.", "log", "2025-06-01")
    ingest("Server B uses Python 3.9.", "wiki", "2025-01-15")
    graph = graph_store.build_graph(session)
    for claim_id in (1, 2, 3):
        assert graph_store.lineage(graph, claim_id) == [1, 2, 3]
    assert graph_store.lineage(graph, 4) == [4]
    assert graph_store.lineage(graph, 99) == []


def test_dependents_are_transitive_and_stale_shows_in_display_status(ingest, session, pipeline):
    ingest("Server A uses Python 3.10.", "wiki", "2025-01-15")
    library = ingest("Server A supports legacy-auth-lib (requires Python <= 3.11).",
                     "wiki", "2025-02-01").claim
    graph = graph_store.build_graph(session)
    assert graph_store.dependents(graph, 1) == [library.id]
    assert graph_store.dependents(graph, library.id) == []
    assert graph.nodes[f"claim:{library.id}"]["display_status"] == "active"

    ingest("Server A migrated to Python 3.12.", "log", "2025-06-01")
    graph = graph_store.build_graph(session)
    node = graph.nodes[f"claim:{library.id}"]
    assert (node["status"], node["display_status"], node["is_stale"]) == ("active", "stale", True)


def test_cytoscape_export_shape(ingest, session):
    ingest("Alice's office is in Berlin.", "hr", "2025-02-01")
    ingest("Alice's office is in Munich.", "directory", "2025-02-01")
    elements = graph_store.to_cytoscape(graph_store.build_graph(session))
    ids = {node["data"]["id"] for node in elements["nodes"]}
    assert {"entity:1", "claim:1", "claim:2", "source:1", "source:2"} == ids
    for edge in elements["edges"]:
        assert edge["data"]["source"] in ids and edge["data"]["target"] in ids
    assert len({edge["data"]["id"] for edge in elements["edges"]}) == len(elements["edges"])
    contradicts = [e["data"] for e in elements["edges"] if e["data"]["type"] == "CONTRADICTS"]
    assert [(e["source"], e["target"]) for e in contradicts] == [("claim:2", "claim:1")]
    statuses = {n["data"]["display_status"] for n in elements["nodes"]
                if n["data"]["kind"] == "claim"}
    assert statuses == {"contested"}
