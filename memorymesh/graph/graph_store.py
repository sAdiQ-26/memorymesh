"""In-memory memory graph, rebuilt from the database on demand.

The database (`edges` table) is the source of truth; the networkx graph is a
read-only view used for traversal and for the UI. Node ids are "kind:id",
e.g. "claim:3", "entity:1", "source:2".
"""

from __future__ import annotations

import networkx as nx
from sqlalchemy import select
from sqlalchemy.orm import Session

from memorymesh.core.models import BELIEVED, Claim, Edge, EdgeType, Entity, Source
from memorymesh.core.timeutil import fmt


def node_id(kind: str, id_: int) -> str:
    return f"{kind}:{id_}"


def display_status(claim: Claim) -> str:
    """Status shown in the UI: a believed claim that is flagged shows as "stale"."""
    if claim.is_stale and claim.status in BELIEVED:
        return "stale"
    return claim.status


def build_graph(session: Session) -> nx.MultiDiGraph:
    graph = nx.MultiDiGraph()
    for entity in session.scalars(select(Entity)):
        graph.add_node(node_id("entity", entity.id), kind="entity", ref=entity.id,
                       label=entity.canonical_name, type=entity.type)
    for source in session.scalars(select(Source)):
        graph.add_node(node_id("source", source.id), kind="source", ref=source.id,
                       label=source.name, source_kind=source.kind,
                       reliability=source.reliability)
    for claim in session.scalars(select(Claim)):
        graph.add_node(
            node_id("claim", claim.id), kind="claim", ref=claim.id,
            label=f"{claim.predicate.replace('_', ' ')}: {claim.object_value}",
            subject=claim.subject.canonical_name, predicate=claim.predicate,
            value=claim.object_value, status=claim.status, display_status=display_status(claim),
            is_stale=claim.is_stale, confidence=round(claim.confidence, 4),
            context=claim.context or {}, valid_from=fmt(claim.valid_from),
            valid_to=fmt(claim.valid_to),
        )
    for edge in session.scalars(select(Edge).order_by(Edge.id)):
        graph.add_edge(node_id(edge.src_kind, edge.src_id), node_id(edge.dst_kind, edge.dst_id),
                       key=edge.type, type=edge.type, ref=edge.id)
    return graph


def _typed(graph: nx.MultiDiGraph, edge_type: EdgeType) -> nx.DiGraph:
    """Plain directed subgraph containing only edges of one type."""
    sub = nx.DiGraph()
    sub.add_nodes_from(graph.nodes)
    sub.add_edges_from((u, v) for u, v, key in graph.edges(keys=True) if key == edge_type.value)
    return sub


def dependents(graph: nx.MultiDiGraph, claim_id: int) -> list[int]:
    """Claims that rest on this claim, directly or through other claims."""
    node = node_id("claim", claim_id)
    if node not in graph:
        return []
    depends_on = _typed(graph, EdgeType.DEPENDS_ON)
    return sorted(graph.nodes[n]["ref"] for n in nx.ancestors(depends_on, node))


def lineage(graph: nx.MultiDiGraph, claim_id: int) -> list[int]:
    """The supersession chain a claim belongs to, oldest first.

    SUPERSEDES edges point from the newer claim to the older one.
    """
    node = node_id("claim", claim_id)
    if node not in graph:
        return []
    supersedes = _typed(graph, EdgeType.SUPERSEDES)
    members = {node} | nx.ancestors(supersedes, node) | nx.descendants(supersedes, node)
    chain = supersedes.subgraph(members)
    try:
        ordered = list(reversed(list(nx.topological_sort(chain))))
    except nx.NetworkXUnfeasible:  # a cycle should be impossible; fall back to id order
        ordered = sorted(members)
    return [graph.nodes[n]["ref"] for n in ordered]


def to_cytoscape(graph: nx.MultiDiGraph) -> dict:
    """Nodes and edges in the JSON shape Cytoscape.js expects."""
    nodes = [{"data": {"id": name, **attrs}} for name, attrs in graph.nodes(data=True)]
    edges = [
        {"data": {"id": f"e{attrs['ref']}", "source": u, "target": v, "type": attrs["type"]}}
        for u, v, attrs in graph.edges(data=True)
    ]
    return {"nodes": nodes, "edges": edges}
