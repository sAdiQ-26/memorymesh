"""End to end: run the whole demo scenario and assert the final state of memory.

The final states are asserted here directly against the database, independently
of the `expect` entries in scenario.yaml, so a wrong expectation in the YAML
cannot make this test pass.
"""

from __future__ import annotations

import pytest
from sqlalchemy import select

from memorymesh.core.models import (
    Claim, ClaimRevision, Conflict, DecisionLog, Dependency, Edge, Entity,
)
from memorymesh.core.timeutil import FixedClock, fmt
from memorymesh.demo.run import format_report, load_scenario, main, run_scenario
from memorymesh.retrieval.query import QueryService

PY = "uses_python_version"


@pytest.fixture()
def demo(session):
    report = run_scenario(session, load_scenario())
    query = QueryService(session, clock=FixedClock("2025-09-01"))
    return report, session, query


def claims(session, subject, predicate):
    rows = session.scalars(
        select(Claim).join(Entity, Claim.subject_entity_id == Entity.id)
        .where(Entity.canonical_name == subject, Claim.predicate == predicate)
        .order_by(Claim.valid_from, Claim.id))
    return [(c.object_value, fmt(c.valid_from), fmt(c.valid_to), c.status) for c in rows]


def test_every_scenario_expectation_is_met(demo):
    report, _, _ = demo
    failed = [(s.index, s.title, s.outcome) for s in report.steps if not s.ok]
    assert failed == []
    assert all(step.checks for step in report.steps)  # no step goes unchecked


def test_decisions_in_order(demo):
    _, session, _ = demo
    actions = [log.action for log in session.scalars(select(DecisionLog).order_by(DecisionLog.id))]
    assert actions == [
        "ADD", "ADD",                                  # Server A 3.10, legacy-auth-lib
        "ADD", "CONTRADICT",                           # Alice: Berlin, Munich
        "ADD", "COEXIST",                              # Orders DB: staging, production
        "ADD", "CORROBORATE", "CORROBORATE",           # Server B, three sources
        "ADD", "REFINE",                               # Bob
        "SUPERSEDE", "MARK_STALE",                     # Server A 3.12, library goes stale
        "CORROBORATE",                                 # monitoring confirms 3.12
        "RETROACTIVE_INSERT",                          # April 3.11
        "REJECT", "REJECT",                            # rumour, impossible date
    ]


def test_case_1_and_2_server_a_timeline(demo):
    _, session, _ = demo
    assert claims(session, "Server A", PY) == [
        ("3.10", "2025-01-15", "2025-04-01", "superseded"),
        ("3.11", "2025-04-01", "2025-05-01", "superseded"),
        ("3.10", "2025-05-01", "2025-06-01", "superseded"),
        ("3.12", "2025-06-01", "now", "active"),
        ("2.7", "2025-08-01", "now", "rejected"),
    ]
    current = session.scalars(select(Claim).where(Claim.object_value == "3.12")).one()
    assert len(current.evidence) == 2 and current.confidence > 0.95


def test_case_3_context_coexistence(demo):
    _, session, query = demo
    assert claims(session, "Orders DB", "uses_postgres_version") == [
        ("16", "2025-03-01", "now", "active"), ("14", "2025-03-01", "now", "active")]
    for environment, version in (("staging", "16"), ("production", "14")):
        answer = query.get("Orders DB", "uses_postgres_version", {"environment": environment})
        assert answer.answer.value == version and answer.open_conflicts == []


def test_case_4_unresolved_contradiction(demo):
    _, session, query = demo
    assert claims(session, "Alice", "office_location") == [
        ("Berlin", "2025-02-01", "now", "contested"),
        ("Munich", "2025-02-01", "now", "contested")]
    conflict = session.scalars(select(Conflict)).one()
    assert conflict.status == "open" and conflict.resolved_at is None
    answer = query.get("Alice", "office_location")
    assert answer.answer.status == "contested" and len(answer.open_conflicts) == 1
    # Each side is penalised by the other: 0.8075 * (1 - 0.5 * 0.8075).
    assert answer.answer.stored_confidence == pytest.approx(0.4815, abs=1e-3)


def test_case_5_rejections_are_stored_with_reasons(demo):
    _, session, query = demo
    rejected = session.scalars(select(Claim).where(Claim.status == "rejected")
                               .order_by(Claim.id)).all()
    assert [(c.subject.canonical_name, c.object_value) for c in rejected] == [
        ("Server A", "2.7"), ("Server C", "3.9")]
    assert all(c.rejection_reason for c in rejected)
    rules = [session.scalars(select(DecisionLog).where(DecisionLog.new_claim_id == c.id)).one().rule
             for c in rejected]
    assert rules == ["reject_low_credibility", "reject_predates_entity"]
    assert not query.get("Server C", PY).found
    assert query.get("Server A", PY).answer.value == "3.12"


def test_case_6_corroboration_merges_three_sources_into_one_claim(demo):
    _, session, _ = demo
    assert claims(session, "Server B", PY) == [("3.11", "2025-03-10", "now", "active")]
    claim = session.scalars(
        select(Claim).join(Entity, Claim.subject_entity_id == Entity.id)
        .where(Entity.canonical_name == "Server B")).one()
    assert sorted(e.source.name for e in claim.evidence) == [
        "deploy log", "monitoring agent", "ops wiki"]
    # noisy-OR of 0.76, 0.855 and 0.8075
    assert claim.confidence == pytest.approx(1 - 0.24 * 0.145 * 0.1925, abs=1e-4)


def test_case_7_refinement(demo):
    _, session, query = demo
    assert claims(session, "Bob", "works_in") == [
        ("Engineering", "2025-03-15", "now", "refined"),
        ("Engineering/Platform", "2025-05-20", "now", "active")]
    assert query.get("Bob", "works_in").answer.value == "Engineering/Platform"


def test_case_8_dependency_staleness(demo):
    _, session, _ = demo
    library = session.scalars(select(Claim).where(Claim.predicate == "supports_library")).one()
    assert library.status == "active" and library.is_stale
    assert "3.12" in library.stale_reason
    dependency = session.scalars(select(Dependency)).one()
    assert (dependency.on_predicate, dependency.operator, dependency.value) == (PY, "<=", "3.11")
    stale_log = session.scalars(select(DecisionLog).where(DecisionLog.action == "MARK_STALE")).one()
    assert stale_log.rule == "dependency_violated" and library.id in stale_log.affected_claim_ids
    # Still stale after the retroactive insert: the current value is 3.12 throughout.
    assert session.scalars(select(DecisionLog).where(DecisionLog.action == "CLEAR_STALE")).all() == []


def test_case_9_bitemporal_queries(demo):
    _, _, query = demo
    assert query.get("Server A", PY).answer.value == "3.12"
    assert query.get("Server A", PY, as_of_valid_time="2025-03-15").answer.value == "3.10"
    assert query.get("Server A", PY, as_of_valid_time="2025-04-15").answer.value == "3.11"
    believed = query.get("Server A", PY, as_of_record_time="2025-05-01").answer
    assert (believed.value, believed.status, believed.valid_to) == ("3.10", "active", None)
    # On June 15 the system already knew about 3.12 but not yet about April's 3.11.
    june = query.get("Server A", PY, as_of_valid_time="2025-04-15", as_of_record_time="2025-06-15")
    assert june.answer.value == "3.10"


def test_invariants_hold_after_the_run(demo):
    _, session, _ = demo
    all_claims = session.scalars(select(Claim)).all()
    assert len(all_claims) == 14  # nothing deleted: superseded and rejected claims remain
    logs = session.scalars(select(DecisionLog)).all()
    assert all(log.rule and log.reason for log in logs)
    for claim in all_claims:
        # A claim is created either as a decision's new claim or, for the continuation
        # made by a bounded retroactive insert, as one of its affected claims.
        traceable = [log for log in logs if log.new_claim_id == claim.id
                     or claim.id in log.affected_claim_ids]
        assert traceable, f"claim {claim.id} is not traceable to any decision"
        revisions = session.scalars(select(ClaimRevision).where(
            ClaimRevision.claim_id == claim.id).order_by(ClaimRevision.id)).all()
        assert revisions, f"claim {claim.id} has no revision"
        last = revisions[-1]
        assert (last.status, last.valid_to, last.is_stale) == (
            claim.status, claim.valid_to, claim.is_stale)
        assert all(r.decision_id is not None for r in revisions)
        assert 0.0 <= claim.confidence <= 1.0
        assert claim.valid_to is None or claim.valid_to > claim.valid_from
    edge_types = {edge.type for edge in session.scalars(select(Edge))}
    assert edge_types == {"SUPERSEDES", "REFINES", "CONTRADICTS", "COEXISTS_WITH",
                          "DEPENDS_ON", "DERIVED_FROM", "SUPPORTS", "ABOUT"}


def test_report_is_readable_and_cli_exits_zero(demo, capsys):
    report, _, _ = demo
    text = format_report(report)
    assert "RETROACTIVE_INSERT" in text and "all expectations met" in text
    assert "MISMATCH" not in text
    assert main([]) == 0
    assert "all expectations met" in capsys.readouterr().out


def test_report_flags_a_wrong_expectation(session):
    """The checks are real: a scenario with a wrong expectation fails."""
    scenario = load_scenario()
    scenario["steps"] = [dict(scenario["steps"][0], expect="REJECT")]
    report = run_scenario(session, scenario)
    assert not report.passed
    assert "MISMATCH" in format_report(report)
