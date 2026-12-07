"""M4: dependency propagation."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import select

from memorymesh.core.models import ClaimRevision, DecisionLog, Dependency, Edge, EdgeType
from memorymesh.extraction.base import DependencyCondition

LIBRARY = "Server A supports legacy-auth-lib (requires Python <= 3.11)."


def stale_logs(session):
    return [(d.action, d.rule) for d in session.scalars(
        select(DecisionLog).where(DecisionLog.action.in_(["MARK_STALE", "CLEAR_STALE"]))
        .order_by(DecisionLog.id))]


def test_satisfied_dependency_is_recorded_and_not_stale(ingest, session):
    python = ingest("Server A uses Python 3.10.", "wiki", "2025-01-15").claim
    result = ingest(LIBRARY, "wiki", "2025-02-01")
    library = result.claim
    dependency = session.scalars(select(Dependency)).one()
    assert (dependency.claim_id, dependency.on_entity_id, dependency.on_predicate) == (
        library.id, python.subject_entity_id, "uses_python_version")
    assert (dependency.operator, dependency.value) == ("<=", "3.11")
    assert library.is_stale is False and result.follow_ups == []
    edge = session.scalars(select(Edge).where(Edge.type == EdgeType.DEPENDS_ON.value)).one()
    assert (edge.src_id, edge.dst_id) == (library.id, python.id)


def test_change_that_still_satisfies_the_condition_does_not_flag(ingest, session):
    ingest("Server A uses Python 3.10.", "wiki", "2025-01-15")
    library = ingest(LIBRARY, "wiki", "2025-02-01").claim
    result = ingest("Server A was upgraded to Python 3.11", "log", "2025-04-01")
    assert result.decision.action == "SUPERSEDE"
    assert library.is_stale is False and stale_logs(session) == []


def test_change_that_breaks_the_condition_flags_the_dependent_claim(ingest, session):
    ingest("Server A uses Python 3.10.", "wiki", "2025-01-15")
    library = ingest(LIBRARY, "wiki", "2025-02-01").claim
    result = ingest("Server A migrated to Python 3.12.", "log", "2025-06-01")

    assert library.is_stale is True
    assert library.status == "active"  # flagged for re-evaluation, not removed
    assert "<= 3.11" in library.stale_reason and "3.12" in library.stale_reason
    [follow_up] = result.follow_ups
    assert (follow_up.action, follow_up.rule) == ("MARK_STALE", "dependency_violated")
    assert follow_up.affected_claim_ids == [library.id]
    assert follow_up.recorded_at == datetime(2025, 6, 1)
    revisions = session.scalars(select(ClaimRevision).where(
        ClaimRevision.claim_id == library.id).order_by(ClaimRevision.id)).all()
    assert [r.is_stale for r in revisions] == [False, True]


def test_flag_is_cleared_when_the_condition_holds_again(ingest, session):
    ingest("Server A uses Python 3.10.", "wiki", "2025-01-15")
    library = ingest(LIBRARY, "wiki", "2025-02-01").claim
    ingest("Server A migrated to Python 3.12.", "log", "2025-06-01")
    assert library.is_stale
    ingest("Server A rolled back to Python 3.11", "log", "2025-07-01")
    assert library.is_stale is False and library.stale_reason is None
    assert stale_logs(session) == [("MARK_STALE", "dependency_violated"),
                                   ("CLEAR_STALE", "dependency_restored")]


def test_dependent_created_while_condition_is_already_broken_is_flagged_at_once(ingest):
    ingest("Server A uses Python 3.12", "log", "2025-06-01")
    result = ingest(LIBRARY, "wiki", "2025-06-10")
    assert result.claim.is_stale is True
    assert [f.action for f in result.follow_ups] == ["MARK_STALE"]


def test_dependency_on_an_unknown_slot_is_not_flagged(ingest):
    result = ingest(LIBRARY, "wiki", "2025-02-01")
    assert result.claim.is_stale is False and result.follow_ups == []


def test_staleness_propagates_through_a_chain(ingest, session):
    ingest("Server A uses Python 3.10.", "wiki", "2025-01-15")
    library = ingest(LIBRARY, "wiki", "2025-02-01").claim
    auth = ingest(
        "Server A's auth mode is legacy.", "wiki", "2025-02-05",
        depends_on=[DependencyCondition("supports_library", "==", "legacy-auth-lib")],
    ).claim
    assert auth.is_stale is False

    result = ingest("Server A migrated to Python 3.12.", "log", "2025-06-01")
    assert library.is_stale and auth.is_stale
    assert f"claim #{library.id}" in auth.stale_reason and "itself stale" in auth.stale_reason
    assert [f.affected_claim_ids for f in result.follow_ups] == [[library.id], [auth.id]]

    ingest("Server A rolled back to Python 3.11", "log", "2025-07-01")
    assert not library.is_stale and not auth.is_stale


def test_dependency_can_point_at_another_entity(ingest, session):
    ingest("Server B uses Python 3.10.", "wiki", "2025-01-15")
    job = ingest(
        "Server A's batch job is nightly-export.", "wiki", "2025-02-01",
        depends_on=[DependencyCondition("uses_python_version", "<", "3.12", entity="Server B")],
    ).claim
    assert job.is_stale is False
    ingest("Server B migrated to Python 3.12.", "log", "2025-06-01")
    assert job.is_stale is True and "Server B" in job.stale_reason


def test_dependency_prefers_the_dependent_claims_own_context(ingest):
    ingest("Orders DB runs Postgres 16 in staging.", "wiki", "2025-03-01")
    ingest("Orders DB runs Postgres 14 in production.", "wiki", "2025-03-01")
    feature = ingest(
        "Orders DB's partitioning mode is declarative.", "wiki", "2025-03-05",
        context={"environment": "production"},
        depends_on=[DependencyCondition("uses_postgres_version", ">=", "14")],
    ).claim
    assert feature.is_stale is False
    ingest("Orders DB was downgraded to Postgres 13 in staging", "log", "2025-04-01")
    assert feature.is_stale is False  # staging change does not affect a production claim
    ingest("Orders DB was downgraded to Postgres 13 in production", "log", "2025-05-01")
    assert feature.is_stale is True


def test_rejected_claims_get_no_dependencies(ingest, session):
    ingest("Server A supports legacy-auth-lib", "log", "2025-01-01")
    ingest("Server A uses Python 3.10.", "wiki", "2025-01-15")
    result = ingest(LIBRARY, "wiki", "2025-06-01", valid_to="2025-01-01")
    assert result.decision.action == "REJECT"
    assert session.scalars(select(Dependency)).all() == []


def test_resumed_claim_inherits_dependencies(ingest, session):
    ingest("Server A uses Python 3.10.", "wiki", "2025-01-15")
    # A single-valued claim with a dependency, later split by a bounded insert.
    ingest("Alice's office is in Berlin.", "hr", "2025-02-01",
           depends_on=[DependencyCondition("uses_python_version", "<=", "3.11",
                                           entity="Server A")])
    # The office patterns have no "briefly" form, so the bounded window is given explicitly.
    result = ingest("Alice relocated to the Lisbon office", "hr", "2025-04-01",
                    valid_to="2025-05-01", recorded_at="2025-07-01")
    assert result.decision.action == "RETROACTIVE_INSERT"
    dependencies = session.scalars(select(Dependency).order_by(Dependency.id)).all()
    assert len(dependencies) == 2 and dependencies[0].claim_id != dependencies[1].claim_id


def test_future_dated_change_flags_dependents_once_its_date_arrives(ingest, session, pipeline):
    ingest("Server A uses Python 3.11.", "wiki", "2025-01-15")
    library = ingest(LIBRARY, "wiki", "2025-02-01").claim
    # Recorded on 10 May, effective 1 June: on 10 May the current value is still 3.11.
    announced = ingest("Server A migrated to Python 3.12.", "log", "2025-06-01",
                       recorded_at="2025-05-10")
    assert announced.decision.action == "SUPERSEDE"
    assert library.is_stale is False and stale_logs(session) == []

    # The next ingestion after 1 June notices that the date has arrived.
    later = ingest("Bob works in Engineering.", "hr", "2025-06-05")
    assert library.is_stale is True and "3.12" in library.stale_reason
    [due] = [f for f in later.follow_ups if f.action == "MARK_STALE"]
    assert due.recorded_at == datetime(2025, 6, 5)
    revisions = session.scalars(select(ClaimRevision).where(
        ClaimRevision.claim_id == library.id).order_by(ClaimRevision.id)).all()
    assert [r.is_stale for r in revisions] == [False, True]


def test_recheck_is_idempotent_and_propagates_transitively(ingest, session, pipeline):
    ingest("Server A uses Python 3.11.", "wiki", "2025-01-15")
    library = ingest(LIBRARY, "wiki", "2025-02-01").claim
    feature = ingest("Server B supports sso-plugin.", "wiki", "2025-02-02", depends_on=[
        DependencyCondition(predicate="supports_library", operator="==",
                            value="legacy-auth-lib", entity="Server A")]).claim
    ingest("Server A migrated to Python 3.12.", "log", "2025-06-01", recorded_at="2025-05-10")
    assert (library.is_stale, feature.is_stale) == (False, False)

    logs = pipeline.recheck_dependencies("2025-06-02")
    assert [(log.action, log.affected_claim_ids) for log in logs] == [
        ("MARK_STALE", [library.id]), ("MARK_STALE", [feature.id])]
    assert "itself stale" in feature.stale_reason
    assert pipeline.recheck_dependencies("2025-06-03") == []


# --- a condition that arrives with a corroboration (v2, item 5b) ---------------------

PLAIN_LIBRARY = "Server A supports legacy-auth-lib."


def test_a_corroboration_keeps_a_new_condition(ingest, session):
    ingest("Server A uses Python 3.10.", "wiki", "2025-01-15")
    library = ingest(PLAIN_LIBRARY, "wiki", "2025-02-01").claim
    result = ingest(LIBRARY, "log", "2025-03-01")
    assert result.decision.action == "CORROBORATE" and result.claim.id == library.id
    dependency = session.scalars(select(Dependency)).one()
    assert (dependency.claim_id, dependency.on_predicate, dependency.operator,
            dependency.value) == (library.id, "uses_python_version", "<=", "3.11")
    assert result.decision.reason.endswith(
        f"also states the condition(s) Server A uses_python_version <= 3.11, "
        f"now kept on #{library.id}")
    assert library.is_stale is False
    upgrade = ingest("Server A migrated to Python 3.12.", "log", "2025-06-01")
    assert library.is_stale is True
    assert [(f.action, f.rule) for f in upgrade.follow_ups] == [
        ("MARK_STALE", "dependency_violated")]


def test_a_repeated_condition_is_not_stored_twice(ingest, session):
    ingest("Server A uses Python 3.10.", "wiki", "2025-01-15")
    ingest(LIBRARY, "wiki", "2025-02-01")
    result = ingest(LIBRARY, "log", "2025-03-01")
    assert result.decision.action == "CORROBORATE"
    assert len(session.scalars(select(Dependency)).all()) == 1
    assert "also states the condition" not in result.decision.reason


def test_a_condition_that_arrives_after_the_change_flags_at_once(ingest, session):
    ingest("Server A uses Python 3.10.", "wiki", "2025-01-15")
    library = ingest(PLAIN_LIBRARY, "wiki", "2025-02-01").claim
    ingest("Server A migrated to Python 3.12.", "log", "2025-06-01")
    assert library.is_stale is False  # no condition known yet
    result = ingest(LIBRARY, "log", "2025-07-01")
    assert result.decision.action == "CORROBORATE" and library.is_stale is True
    assert [(f.action, f.rule) for f in result.follow_ups] == [
        ("MARK_STALE", "dependency_violated")]
