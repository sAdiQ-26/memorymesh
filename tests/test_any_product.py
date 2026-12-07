"""Versions of any product, not only Python, Postgres and Node (Decision 49).

Added post-hoc, after held-out v2 showed that only three products were understood. The
products and sentences here are the developer's own; none comes from the held-out file.
"""

from __future__ import annotations

from datetime import datetime

import pytest
from sqlalchemy import select

from memorymesh.core.models import Claim
from memorymesh.core.predicates import REGISTRY, Cardinality, ValueType
from memorymesh.extraction.rule_based import RuleBasedExtractor
from memorymesh.retrieval.embeddings import HashingEmbedder
from memorymesh.retrieval.nl_parser import find_predicate
from memorymesh.retrieval.query import QueryService

extractor = RuleBasedExtractor()


def read(text: str) -> list[tuple]:
    return [(c.subject, c.predicate, c.object_value, c.negated) for c in extractor.extract(text)]


# --- extraction --------------------------------------------------------------------

@pytest.mark.parametrize("text, expected", [
    ("Server G runs MySQL 8.0.", ("Server G", "uses_mysql_version", "8.0", False)),
    ("Gateway upgraded to Nginx 1.25.", ("Gateway", "uses_nginx_version", "1.25", False)),
    ("Billing API is on Elixir 1.16.", ("Billing API", "uses_elixir_version", "1.16", False)),
    ("The web app moved to Vue 3.", ("web app", "uses_vue_version", "3", False)),
    ("Search API uses Kafka 3.7.", ("Search API", "uses_kafka_version", "3.7", False)),
    ("We upgraded Gateway to Envoy 1.30.", ("Gateway", "uses_envoy_version", "1.30", False)),
    ("Search API no longer runs Elasticsearch 7.",
     ("Search API", "uses_elasticsearch_version", "7", True)),
])
def test_any_capitalised_product_before_a_version_is_read(text, expected):
    assert read(text) == [expected]


def test_known_spellings_still_map_to_their_product():
    assert read("Server G runs py 3.12.") == [("Server G", "uses_python_version", "3.12", False)]
    assert read("Server G runs PostgreSQL 16.") == [
        ("Server G", "uses_postgres_version", "16", False)]


@pytest.mark.parametrize("text", [
    "Kiran is on Floor 3.", "The office moved to Building 7.", "Asha moved to Sector 62.",
    "The launch moved to March 2027.", "The team moved to Sprint 14.",
    "Rita is no longer on Payments.",
    # Decision 54: before it, these stored uses_q_version 3 and uses_release_version 5.
    "The release moved to Q3.", "Billing Service moved to Release 5.",
])
def test_dates_places_and_units_are_not_products(text):
    assert not [c for c in extractor.extract(text) if c.predicate.endswith("_version")]


def test_a_switch_between_two_products_is_not_a_new_version_of_the_first():
    # Before Decision 49 this stored "MySQL 16". Now it is not understood (a known limit).
    assert read("Server H migrated from MySQL 5.7 to Postgres 16.") == []


def test_a_later_clause_with_its_own_subject_keeps_it():
    # Before, the second clause got the subject "Server G Server H".
    assert read("Server G runs MySQL 8.0 and Server H runs 5.7.") == [
        ("Server G", "uses_mysql_version", "8.0", False),
        ("Server H", "uses_mysql_version", "5.7", False)]


def test_a_dependency_on_any_product_is_kept():
    [claim] = extractor.extract("Server G supports orm-kit (requires MySQL >= 8).")
    assert [(d.predicate, d.operator, d.value) for d in claim.dependencies] == [
        ("uses_mysql_version", ">=", "8")]


# --- registry ----------------------------------------------------------------------

def test_a_product_without_a_spec_gets_the_version_rules():
    spec = REGISTRY.get("uses_mysql_version")
    assert spec.cardinality == Cardinality.SINGLE and spec.time_varying
    assert spec.value_type == ValueType.VERSION and spec.half_life_days == 365
    assert REGISTRY.get("favourite_colour").cardinality == Cardinality.MULTI  # unchanged
    assert "uses_mysql_version" not in REGISTRY.names()  # nothing is added to the registry


def test_a_product_version_is_never_mapped_onto_another_product():
    embedder = HashingEmbedder()
    assert REGISTRY.canonical("uses_mysql_version", embedder) == "uses_mysql_version"
    assert REGISTRY.canonical("uses_pg_version", embedder) == "uses_postgres_version"
    assert REGISTRY.canonical("uses_nodejs_version") == "uses_node_version"


# --- pipeline ----------------------------------------------------------------------

def claims_by_value(session) -> dict[tuple[str, str], Claim]:
    return {(c.predicate, c.object_value): c for c in session.scalars(select(Claim))}


def test_a_newer_version_supersedes_and_other_products_keep_their_own_slot(ingest, session):
    ingest("Server G runs MySQL 5.7.", "wiki", "2024-01-10")
    ingest("Server G runs Nginx 1.24.", "wiki", "2024-01-10")
    result = ingest("Server G upgraded to MySQL 8.0.", "log", "2025-03-01")
    assert (result.decision.action, result.decision.rule) == (
        "SUPERSEDE", "supersede_or_retroactive")
    claims = claims_by_value(session)
    assert claims[("uses_mysql_version", "5.7")].valid_to == datetime(2025, 3, 1)
    assert claims[("uses_mysql_version", "8.0")].valid_to is None
    assert claims[("uses_nginx_version", "1.24")].valid_to is None


def test_no_longer_runs_ends_the_version(ingest, session):
    ingest("Search API runs Elasticsearch 7.", "wiki", "2024-01-10")
    result = ingest("Search API no longer runs Elasticsearch 7.", "log", "2025-02-01")
    assert (result.decision.action, result.decision.rule) == ("END", "end_negated_claim")
    [claim] = session.scalars(select(Claim)).all()
    assert claim.valid_to == datetime(2025, 2, 1)


def test_a_dependency_on_any_product_goes_stale(ingest, session):
    ingest("Server G runs MySQL 8.0.", "wiki", "2024-01-10")
    ingest("Server G supports orm-kit (requires MySQL >= 8).", "wiki", "2024-02-01")
    ingest("Server G was downgraded to MySQL 5.7.", "log", "2025-03-01")
    assert claims_by_value(session)[("supports_library", "orm-kit")].is_stale


# --- questions ---------------------------------------------------------------------

def test_questions_about_any_product_version(ingest, session, clock):
    ingest("Server G runs MySQL 5.7.", "wiki", "2024-01-10")
    ingest("Server G runs Nginx 1.24.", "wiki", "2024-01-10")
    ingest("Server G upgraded to MySQL 8.0.", "log", "2025-03-01")
    query = QueryService(session, clock=clock)
    now = query.ask("What MySQL version does Server G run?")
    assert now.question_type == "specific" and now.answers[0].answer.value == "8.0"
    past = query.ask("What MySQL version did Server G run in June 2024?")
    assert past.answers[0].answer.value == "5.7"
    history = query.ask("Show the history of Server G's MySQL version")
    assert [h.value for h in history.history] == ["5.7", "8.0"]  # Nginx is not mixed in
    assert query.ask("What is the version of Nginx on Server G?").answers[0].answer.value == "1.24"
    assert query.ask("What Kafka version does Server G run?").abstained


def test_find_predicate_reads_any_product_version():
    assert find_predicate("Which Vue version does the web app use?") == "uses_vue_version"
    assert find_predicate("What is the version of MySQL on Server G?") == "uses_mysql_version"
    assert find_predicate("Which Python version does Server G run?") == "uses_python_version"
    assert find_predicate("Which version does Server G run?") is None
