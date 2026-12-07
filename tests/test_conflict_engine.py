"""M3: every ConflictEngine rule, the decision log, and conflict resolution."""

from __future__ import annotations

from datetime import datetime
from itertools import permutations

import pytest
from sqlalchemy import select

from memorymesh.core.models import (
    BELIEVED, Action, Claim, ClaimEvidence, ClaimRevision, Conflict, DecisionLog, Edge,
    EdgeType, Source,
)
from memorymesh.core.predicates import REGISTRY
from memorymesh.engine.conflict import ConflictEngine
from memorymesh.engine.pipeline import IngestionPipeline, SourceInput
from memorymesh.engine.rules import RULES, resolve_dominant_evidence
from memorymesh.engine.types import Candidate, RuleContext
from memorymesh.extraction.base import Verdict
from tests.conftest import SOURCES


def edges(session, type_: EdgeType):
    return {(e.src_kind, e.src_id, e.dst_kind, e.dst_id)
            for e in session.scalars(select(Edge).where(Edge.type == type_.value))}


# --- rule order and purity ----------------------------------------------------

def test_rules_run_in_the_documented_order():
    # v2 item 3 added end_negated_claim (first: a negation never reaches the rules that
    # store claims) and contradict_hedged_challenge (before the same-period and
    # supersede rules, so a hedged statement can never replace a firmer claim).
    assert [r.name for r in RULES] == [
        "end_negated_claim",
        "reject_invalid_interval", "reject_predates_entity", "corroborate_same_value",
        "corroborate_less_specific", "refine_more_specific", "coexist_multi_valued",
        "reject_low_credibility", "contradict_hedged_challenge",
        "contradict_same_period", "extend_same_value_backward",
        "supersede_or_retroactive", "coexist_different_context", "add_new",
    ]
    assert [d["order"] for d in ConflictEngine().describe()] == list(range(1, 15))


def test_rules_are_pure_and_work_without_a_database():
    candidate = Candidate(
        subject_id=1, subject_name="Server A", predicate="uses_python_version", value="3.12",
        context={}, context_key="", valid_from=datetime(2025, 6, 1), valid_to=None,
        strength=0.855, source_name="deploy log", raw_text="Server A migrated to Python 3.12.",
    )
    existing = Claim(
        id=7, subject_entity_id=1, predicate="uses_python_version", object_value="3.10",
        object_type="version", raw_text="Server A uses Python 3.10.", context={}, context_key="",
        valid_from=datetime(2025, 1, 15), valid_to=None, recorded_at=datetime(2025, 1, 15),
        status="active", confidence=0.76, source_id=1,
    )
    spec = REGISTRY.get("uses_python_version")
    decision = ConflictEngine().decide(RuleContext(candidate, spec, slot=[existing]))
    assert decision.action == Action.SUPERSEDE and decision.rule == "supersede_or_retroactive"
    assert decision.plan.clip == [(7, datetime(2025, 6, 1))]
    assert existing.valid_to is None  # the rule did not mutate anything

    assert ConflictEngine().decide(RuleContext(candidate, spec, slot=[])).action == Action.ADD


# --- ADD / UNPARSED -------------------------------------------------------------

def test_add_new(ingest, session):
    result = ingest("Server A uses Python 3.10.", "wiki", "2025-01-15")
    assert result.decision.action == "ADD" and result.decision.rule == "add_new"
    claim = result.claim
    assert (claim.predicate, claim.object_value, claim.status) == (
        "uses_python_version", "3.10", "active")
    assert claim.valid_from == datetime(2025, 1, 15) and claim.valid_to is None
    assert claim.confidence == pytest.approx(0.76)
    assert ("claim", claim.id, "entity", claim.subject_entity_id) in edges(session, EdgeType.ABOUT)
    assert ("source", claim.source_id, "claim", claim.id) in edges(session, EdgeType.SUPPORTS)


def test_unparsed_statement_is_logged_not_dropped(ingest, session):
    result = ingest("What a lovely day.", "wiki", "2025-01-15")
    assert result.decision.action == "UNPARSED" and result.claim is None
    assert session.scalars(select(Claim)).all() == []
    assert session.scalars(select(DecisionLog)).one().input_text == "What a lovely day."


# --- CORROBORATE ----------------------------------------------------------------

def test_corroborate_same_value_adds_evidence_not_a_claim(ingest, session):
    first = ingest("Server B uses Python 3.11.", "wiki", "2025-03-10")
    second = ingest("server-b is on Py 3.11", "monitor", "2025-03-12")
    assert second.decision.action == "CORROBORATE"
    assert second.decision.rule == "corroborate_same_value"
    assert second.claim.id == first.claim.id
    assert len(session.scalars(select(Claim)).all()) == 1
    assert [e.source.name for e in first.claim.evidence] == ["ops wiki", "monitoring agent"]
    assert second.decision.new_claim_id is None
    assert second.decision.affected_claim_ids == [first.claim.id]
    assert first.claim.valid_from == datetime(2025, 3, 10)  # start is not moved later


def test_less_specific_restatement_corroborates_the_specific_claim(ingest, session):
    specific = ingest("Server A uses Python 3.12.4", "log", "2025-06-01")
    vague = ingest("Server A uses Python 3", "wiki", "2025-06-10")
    assert vague.decision.rule == "corroborate_less_specific"
    assert vague.claim.id == specific.claim.id
    assert len(session.scalars(select(Claim)).all()) == 1


def test_same_value_observed_earlier_moves_the_start_back(ingest, timeline):
    ingest("Server A uses Python 3.10.", "wiki", "2025-01-15")
    later = ingest("Server A migrated to Python 3.12.", "log", "2025-06-01")
    early = ingest("Server A is running Python 3.12", "monitor", "2025-05-01",
                   recorded_at="2025-06-10")
    assert early.decision.action == "CORROBORATE"
    assert early.decision.rule == "extend_same_value_backward"
    assert early.claim.id == later.claim.id
    assert timeline() == [
        ("3.10", "2025-01-15", "2025-05-01", "superseded"),
        ("3.12", "2025-05-01", "now", "active"),
    ]


# --- SUPERSEDE / RETROACTIVE_INSERT -----------------------------------------------

def test_supersede_canonical_example(ingest, session, timeline):
    m1 = ingest("Server A uses Python 3.10.", "wiki", "2025-01-15").claim
    result = ingest("Server A migrated to Python 3.12.", "log", "2025-06-01")
    m2 = result.claim
    assert result.decision.action == "SUPERSEDE"
    assert timeline() == [
        ("3.10", "2025-01-15", "2025-06-01", "superseded"),
        ("3.12", "2025-06-01", "now", "active"),
    ]
    assert m1.superseded_by_id == m2.id and m2.supersedes_id == m1.id
    assert ("claim", m2.id, "claim", m1.id) in edges(session, EdgeType.SUPERSEDES)
    assert result.decision.affected_claim_ids == [m1.id]
    assert len(session.scalars(select(Claim)).all()) == 2  # nothing deleted


def test_retroactive_open_ended_insert_lands_between_neighbours(ingest, session, timeline):
    m1 = ingest("Server A uses Python 3.10.", "wiki", "2025-01-15").claim
    m3 = ingest("Server A migrated to Python 3.12.", "log", "2025-06-01").claim
    result = ingest("Server A was upgraded to Python 3.11", "log", "2025-04-01",
                    recorded_at="2025-07-10")
    m2 = result.claim
    assert result.decision.action == "RETROACTIVE_INSERT"
    assert timeline() == [
        ("3.10", "2025-01-15", "2025-04-01", "superseded"),
        ("3.11", "2025-04-01", "2025-06-01", "superseded"),
        ("3.12", "2025-06-01", "now", "active"),
    ]
    assert (m1.superseded_by_id, m2.supersedes_id, m2.superseded_by_id, m3.supersedes_id) == (
        m2.id, m1.id, m3.id, m2.id)


def test_retroactive_bounded_insert_splits_and_resumes(ingest, session, timeline):
    m1 = ingest("Server A uses Python 3.10.", "wiki", "2025-01-15").claim
    m3 = ingest("Server A migrated to Python 3.12.", "log", "2025-06-01").claim
    result = ingest("Server A briefly ran Python 3.11 in April 2025.", "log",
                    recorded_at="2025-07-10")
    m2 = result.claim
    assert result.decision.action == "RETROACTIVE_INSERT"
    assert timeline() == [
        ("3.10", "2025-01-15", "2025-04-01", "superseded"),
        ("3.11", "2025-04-01", "2025-05-01", "superseded"),
        ("3.10", "2025-05-01", "2025-06-01", "superseded"),
        ("3.12", "2025-06-01", "now", "active"),
    ]
    resumed = session.scalars(select(Claim).where(
        Claim.object_value == "3.10", Claim.id != m1.id)).one()
    assert (m1.superseded_by_id, m2.superseded_by_id, resumed.supersedes_id) == (
        m2.id, resumed.id, m2.id)
    assert (resumed.superseded_by_id, m3.supersedes_id) == (m3.id, resumed.id)
    assert ("claim", resumed.id, "claim", m1.id) in edges(session, EdgeType.DERIVED_FROM)
    assert [e.source.name for e in resumed.evidence] == ["ops wiki"]
    assert resumed.confidence == pytest.approx(m1.confidence)
    assert resumed.id in result.decision.affected_claim_ids


def test_bounded_insert_into_the_current_claim_resumes_it_as_current(ingest, timeline):
    ingest("Server A uses Python 3.10.", "wiki", "2025-01-15")
    ingest("Server A briefly ran Python 3.11 in April 2025.", "log", recorded_at="2025-07-10")
    assert timeline() == [
        ("3.10", "2025-01-15", "2025-04-01", "superseded"),
        ("3.11", "2025-04-01", "2025-05-01", "superseded"),
        ("3.10", "2025-05-01", "now", "active"),
    ]


def test_claim_older_than_everything_is_inserted_at_the_front(ingest, timeline):
    ingest("Server A uses Python 3.10.", "wiki", "2025-01-15")
    result = ingest("Server A uses Python 3.9", "log", "2024-06-01", recorded_at="2025-02-01")
    assert result.decision.action == "RETROACTIVE_INSERT"
    assert timeline() == [
        ("3.9", "2024-06-01", "2025-01-15", "superseded"),
        ("3.10", "2025-01-15", "now", "active"),
    ]


@pytest.mark.parametrize("order", list(permutations(range(3))))
def test_final_timeline_does_not_depend_on_arrival_order(order, ingest, timeline):
    statements = [
        ("Server A uses Python 3.10.", "wiki", "2025-01-15"),
        ("Server A was upgraded to Python 3.11", "log", "2025-04-01"),
        ("Server A migrated to Python 3.12.", "log", "2025-06-01"),
    ]
    for step, index in enumerate(order):
        text, source, when = statements[index]
        ingest(text, source, when, recorded_at=f"2025-07-0{step + 1}")
    assert timeline() == [
        ("3.10", "2025-01-15", "2025-04-01", "superseded"),
        ("3.11", "2025-04-01", "2025-06-01", "superseded"),
        ("3.12", "2025-06-01", "now", "active"),
    ]


# --- REFINE -----------------------------------------------------------------------

def test_refine_keeps_both_and_links_them(ingest, session):
    broad = ingest("Bob works in Engineering.", "hr", "2025-03-15").claim
    result = ingest("Bob works on the Platform team in Engineering.", "hr", "2025-05-20")
    narrow = result.claim
    assert result.decision.action == "REFINE"
    assert (broad.status, narrow.status) == ("refined", "active")
    assert narrow.object_value == "Engineering/Platform" and narrow.refines_id == broad.id
    assert broad.valid_to is None  # still true, just less specific
    assert ("claim", narrow.id, "claim", broad.id) in edges(session, EdgeType.REFINES)


def test_refinement_then_real_change_supersedes_both(ingest, timeline):
    ingest("Bob works in Engineering.", "hr", "2025-03-15")
    ingest("Bob works on the Platform team in Engineering.", "hr", "2025-05-20")
    result = ingest("Bob works in Sales", "hr", "2025-08-01")
    assert result.decision.action == "SUPERSEDE"
    assert timeline("Bob", "works_in") == [
        ("Engineering", "2025-03-15", "2025-08-01", "refined"),
        ("Engineering/Platform", "2025-05-20", "2025-08-01", "superseded"),
        ("Sales", "2025-08-01", "now", "active"),
    ]


# --- COEXIST ------------------------------------------------------------------------

def test_coexist_in_different_contexts(ingest, session):
    staging = ingest("Orders DB runs Postgres 16 in staging.", "wiki", "2025-03-01")
    production = ingest("Orders DB runs Postgres 14 in production.", "wiki", "2025-03-01")
    assert staging.decision.action == "ADD"
    assert production.decision.action == "COEXIST"
    assert production.decision.rule == "coexist_different_context"
    assert (staging.claim.status, production.claim.status) == ("active", "active")
    assert staging.claim.valid_to is None and production.claim.valid_to is None
    assert ("claim", production.claim.id, "claim", staging.claim.id) in edges(
        session, EdgeType.COEXISTS_WITH)
    assert session.scalars(select(Conflict)).all() == []


def test_supersession_stays_inside_its_own_context(ingest, timeline):
    ingest("Orders DB runs Postgres 16 in staging.", "wiki", "2025-03-01")
    ingest("Orders DB runs Postgres 14 in production.", "wiki", "2025-03-01")
    result = ingest("Orders DB was upgraded to Postgres 15 in production", "log", "2025-07-01")
    assert result.decision.action == "SUPERSEDE"
    assert [(v, s) for v, _, _, s in timeline("Orders DB", "uses_postgres_version")] == [
        ("16", "active"), ("14", "superseded"), ("15", "active")]


def test_coexist_for_multi_valued_predicate(ingest, session):
    results = [ingest("Carol speaks English.", "hr", "2025-01-01"),
               ingest("Carol speaks German.", "hr", "2025-02-01")]
    assert [r.decision.action for r in results] == ["ADD", "COEXIST"]
    assert results[1].decision.rule == "coexist_multi_valued"
    assert {c.status for c in session.scalars(select(Claim))} == {"active"}


def test_unknown_predicate_never_supersedes(ingest, session):
    # "favourite colour" was the example until Decision 50 (it is now a preference and
    # supersedes, see the next test); "car colour" is still an unknown attribute.
    ingest("Alice's car colour is blue.", "hr", "2025-01-01")
    result = ingest("Alice's car colour is green.", "hr", "2025-06-01")
    assert result.decision.action == "COEXIST"
    assert {c.status for c in session.scalars(select(Claim))} == {"active"}


def test_a_favourite_is_a_preference_and_supersedes(ingest, session):
    ingest("Alice's favourite colour is blue.", "hr", "2025-01-01")
    result = ingest("Alice's favourite colour is green.", "hr", "2025-06-01")
    assert (result.decision.action, result.claim.predicate) == ("SUPERSEDE", "prefers")
    assert result.claim.context == {"use": "colour"}


def test_a_favourite_shares_the_slot_of_prefers_for_the_same_use(ingest, session):
    ingest("Rita prefers tea.", "hr", "2025-01-01")
    ingest("Rita prefers Phoenix for backend services.", "hr", "2025-01-01")
    result = ingest("Rita's favourite backend framework is Rails.", "hr", "2025-06-01")
    assert result.decision.action == "SUPERSEDE"   # same use: backend
    active = {(c.object_value, tuple(sorted((c.context or {}).items())))
              for c in session.scalars(select(Claim)) if c.status == "active"}
    assert active == {("tea", ()), ("Rails", (("use", "backend"),))}


# --- CONTRADICT -----------------------------------------------------------------------

def test_contradict_same_period_marks_both_contested(ingest, session):
    berlin = ingest("Alice's office is in Berlin.", "hr", "2025-02-01").claim
    result = ingest("Alice's office is in Munich.", "directory", "2025-02-01")
    munich = result.claim
    assert result.decision.action == "CONTRADICT"
    assert (berlin.status, munich.status) == ("contested", "contested")
    conflict = session.scalars(select(Conflict)).one()
    assert (conflict.claim_a_id, conflict.claim_b_id, conflict.status) == (
        berlin.id, munich.id, "open")
    assert conflict.prior_status_a == "active"
    assert ("claim", munich.id, "claim", berlin.id) in edges(session, EdgeType.CONTRADICTS)
    assert berlin.valid_to is None and munich.valid_to is None


def test_timeless_predicate_conflicts_regardless_of_dates(ingest):
    ingest("Dana was born in Lisbon.", "hr", "2025-01-01")
    result = ingest("Dana was born in Porto.", "directory", "2025-06-01")
    assert result.decision.action == "CONTRADICT"
    assert result.claim.status == "contested"


def test_later_change_closes_a_contested_pair_without_resolving_it(ingest, timeline, session):
    ingest("Alice's office is in Berlin.", "hr", "2025-02-01")
    ingest("Alice's office is in Munich.", "directory", "2025-02-01")
    result = ingest("Alice relocated to the Paris office", "hr", "2025-06-01")
    assert result.decision.action == "SUPERSEDE"
    assert timeline("Alice", "office_location") == [
        ("Berlin", "2025-02-01", "2025-06-01", "contested"),
        ("Munich", "2025-02-01", "2025-06-01", "contested"),
        ("Paris", "2025-06-01", "now", "active"),
    ]
    assert session.scalars(select(Conflict)).one().status == "open"


def test_judge_can_downgrade_a_contradiction_to_coexistence(session, clock):
    class CompatibleJudge:
        def judge(self, new_statement, existing_statement):
            return Verdict.COMPATIBLE

    pipeline = IngestionPipeline(session, judge=CompatibleJudge(), clock=clock)
    pipeline.ingest("Alice's office is in Berlin.", SOURCES["hr"], event_time="2025-02-01")
    [result] = pipeline.ingest("Alice's office is in Munich.", SOURCES["directory"],
                               event_time="2025-02-01")
    assert result.decision.action == "COEXIST"
    assert {c.status for c in session.scalars(select(Claim))} == {"active"}
    assert session.scalars(select(Conflict)).all() == []


def test_unsure_judge_leaves_the_contradiction_in_place(session, clock):
    class UnsureJudge:
        def judge(self, new_statement, existing_statement):
            return Verdict.UNSURE

    pipeline = IngestionPipeline(session, judge=UnsureJudge(), clock=clock)
    pipeline.ingest("Alice's office is in Berlin.", SOURCES["hr"], event_time="2025-02-01")
    [result] = pipeline.ingest("Alice's office is in Munich.", SOURCES["directory"],
                               event_time="2025-02-01")
    assert result.decision.action == "CONTRADICT"


# --- REJECT -----------------------------------------------------------------------------

def test_reject_weak_source_against_established_claim(ingest, session, timeline):
    ingest("Server A migrated to Python 3.12.", "log", "2025-06-01")
    ingest("server-a is running Py 3.12", "monitor", "2025-06-05")
    result = ingest("I heard Server A runs Python 2.7 now.", "rumor", "2025-08-01")
    assert result.decision.action == "REJECT"
    assert result.decision.rule == "reject_low_credibility"
    rejected = result.claim
    assert rejected.status == "rejected" and rejected.object_value == "2.7"
    assert "slack rumor" in rejected.rejection_reason
    assert rejected.confidence == pytest.approx(0.12)
    assert timeline() == [("3.12", "2025-06-01", "now", "active")]  # untouched
    # Stored, with a link to what it contradicted; never silently dropped.
    assert len(session.scalars(select(Claim)).all()) == 2
    assert ("claim", rejected.id, "claim", result.decision.affected_claim_ids[0]) in edges(
        session, EdgeType.CONTRADICTS)


def test_reject_source_below_minimum_credibility(ingest, timeline):
    ingest("Server Z uses Python 3.9", "bot", "2025-01-01")  # 0.475: not "established"
    result = ingest("Server Z runs Python 2.7", "rumor", "2025-03-01")  # 0.19
    assert result.decision.action == "REJECT"
    assert "minimum" in result.decision.reason
    assert timeline("Server Z") == [("3.9", "2025-01-01", "now", "active")]


def test_weak_source_can_still_add_an_uncontested_fact(ingest):
    result = ingest("I heard Server Q runs Python 3.8", "rumor", "2025-03-01")
    assert result.decision.action == "ADD"
    assert result.claim.confidence == pytest.approx(0.12)


def test_credible_source_is_not_rejected(ingest):
    ingest("Server A uses Python 3.10.", "wiki", "2025-01-15")
    assert ingest("Server A migrated to Python 3.12.", "log", "2025-06-01").decision.action == (
        "SUPERSEDE")


def test_reject_claim_dated_before_the_entity_existed(pipeline, ingest, session):
    pipeline.entities.upsert("Server C", type="system", exists_from="2025-03-01")
    result = ingest("Server C uses Python 3.9", "wiki", "2024-01-10", recorded_at="2025-08-02")
    assert result.decision.action == "REJECT"
    assert result.decision.rule == "reject_predates_entity"
    assert result.claim.status == "rejected"
    assert "2025-03-01" in result.claim.rejection_reason


def test_reject_window_that_ends_before_it_starts(ingest):
    result = ingest("Server A uses Python 3.10.", "wiki", "2025-06-01", valid_to="2025-01-01")
    assert result.decision.rule == "reject_invalid_interval"
    assert result.claim.status == "rejected"


# --- audit trail ----------------------------------------------------------------------

def test_every_decision_is_logged_with_confidence_before_and_after(ingest, session):
    m1 = ingest("Server A uses Python 3.10.", "wiki", "2025-01-15").claim
    result = ingest("Server A uses Python 3.10", "log", "2025-02-01")
    log = result.decision
    assert log.action == "CORROBORATE" and log.source_id == result.claim.evidence[-1].source_id
    assert log.confidence_before == {str(m1.id): pytest.approx(0.76)}
    assert log.confidence_after[str(m1.id)] == pytest.approx(1 - 0.24 * 0.145)
    assert log.recorded_at == datetime(2025, 2, 1)
    assert [d.action for d in session.scalars(select(DecisionLog).order_by(DecisionLog.id))] == [
        "ADD", "CORROBORATE"]


def test_every_state_change_appends_a_revision(ingest, session):
    m1 = ingest("Server A uses Python 3.10.", "wiki", "2025-01-15").claim
    ingest("Server A migrated to Python 3.12.", "log", "2025-06-01")
    revisions = session.scalars(
        select(ClaimRevision).where(ClaimRevision.claim_id == m1.id).order_by(ClaimRevision.id)
    ).all()
    assert [(r.status, r.valid_to, r.recorded_at) for r in revisions] == [
        ("active", None, datetime(2025, 1, 15)),
        ("superseded", datetime(2025, 6, 1), datetime(2025, 6, 1)),
    ]
    assert all(r.decision_id is not None for r in revisions)


# --- manual conflict resolution -------------------------------------------------------

@pytest.fixture()
def contested(ingest, session):
    berlin = ingest("Alice's office is in Berlin.", "hr", "2025-02-01").claim
    munich = ingest("Alice's office is in Munich.", "directory", "2025-02-01").claim
    return berlin, munich, session.scalars(select(Conflict)).one()


def test_resolve_keep_a(contested, pipeline, session):
    berlin, munich, conflict = contested
    log = pipeline.resolve_conflict(conflict.id, "keep_a", note="confirmed with Alice")
    assert log.action == "RESOLVE" and "confirmed with Alice" in log.reason
    assert (berlin.status, munich.status) == ("active", "retracted")
    assert munich.retracted_at == datetime(2025, 9, 1)
    assert berlin.confidence == pytest.approx(0.8075)  # penalty lifted
    assert (conflict.status, conflict.resolution) == ("resolved", "keep_a")
    assert len(session.scalars(select(Claim)).all()) == 2  # loser kept


def test_resolve_keep_b_takes_over_the_timeline_position(contested, pipeline, ingest):
    berlin, munich, conflict = contested
    paris = ingest("Alice relocated to the Paris office", "hr", "2025-06-01").claim
    pipeline.resolve_conflict(conflict.id, "keep_b")
    assert (berlin.status, munich.status) == ("retracted", "active")
    assert munich.valid_to == datetime(2025, 6, 1)


def test_resolve_keep_both(contested, pipeline, session):
    berlin, munich, conflict = contested
    pipeline.resolve_conflict(conflict.id, "keep_both")
    assert (berlin.status, munich.status) == ("active", "active")
    assert ("claim", munich.id, "claim", berlin.id) in edges(session, EdgeType.COEXISTS_WITH)


def test_resolve_rejects_bad_input(contested, pipeline):
    _, _, conflict = contested
    with pytest.raises(ValueError):
        pipeline.resolve_conflict(conflict.id, "coin_flip")
    with pytest.raises(LookupError):
        pipeline.resolve_conflict(9999, "keep_a")
    pipeline.resolve_conflict(conflict.id, "keep_a")
    with pytest.raises(ValueError):
        pipeline.resolve_conflict(conflict.id, "keep_a")


# --- accumulated weak support (rejected claims pool) --------------------------------

RUMORS = [SourceInput(f"rumor {i}", "hearsay", 0.2) for i in (1, 2, 3)]  # 0.19 each
FEB = "2025-02-01"
BERLIN = "Alice's office is in Berlin"
MUNICH = "Alice's office is in Munich"


def believed_offices(session):
    claims = session.scalars(select(Claim).where(
        Claim.predicate == "office_location", Claim.status.in_(BELIEVED))).all()
    return sorted((c.object_value, c.status, round(c.confidence, 3)) for c in claims)


def say(pipeline, text, source, recorded=FEB):
    return pipeline.ingest(text, source, event_time=FEB, recorded_at=recorded)[0]


def test_weak_statements_pool_until_they_can_contest(pipeline, session):
    say(pipeline, BERLIN, SOURCES["hr"])                       # 0.8075, established
    first = say(pipeline, MUNICH, RUMORS[0])
    second = say(pipeline, MUNICH, RUMORS[1])
    assert first.decision.action == second.decision.action == "REJECT"
    # 1 - 0.81^2 = 0.34 is still under half of 0.8075.
    assert f"pooled with earlier claim(s) not believed alone: #{first.claim.id}" \
        in second.decision.reason

    third = say(pipeline, MUNICH, RUMORS[2])                   # 1 - 0.81^3 = 0.469
    assert third.decision.action == "CONTRADICT"
    assert "re-opened" in third.decision.reason
    reopened = third.claim
    assert {e.source.name for e in reopened.evidence} == {"rumor 1", "rumor 2", "rumor 3"}
    assert reopened.confidence == pytest.approx(0.468559 * (1 - 0.5 * 0.8075), abs=1e-6)
    derived = edges(session, EdgeType.DERIVED_FROM)
    assert {("claim", reopened.id, "claim", first.claim.id),
            ("claim", reopened.id, "claim", second.claim.id)} <= derived
    # The earlier rejections are kept unchanged: nothing is deleted or revived.
    assert (first.claim.status, second.claim.status) == ("rejected", "rejected")
    assert believed_offices(session) == [("Berlin", "contested", 0.618),
                                         ("Munich", "contested", 0.279)]


@pytest.mark.parametrize("order", list(permutations(range(4))))
def test_pooled_support_does_not_depend_on_arrival_order(order, pipeline, session):
    statements = [(BERLIN, SOURCES["hr"])] + [(MUNICH, rumor) for rumor in RUMORS]
    for step, index in enumerate(order):
        text, source = statements[index]
        say(pipeline, text, source, recorded=f"2025-07-0{step + 1}")
    assert believed_offices(session) == [("Berlin", "contested", 0.618),
                                         ("Munich", "contested", 0.279)]


def test_claims_retracted_by_hand_are_never_pooled(pipeline, session):
    say(pipeline, BERLIN, SOURCES["hr"])
    say(pipeline, MUNICH, SOURCES["directory"])
    conflict = session.scalars(select(Conflict)).one()
    pipeline.resolve_conflict(conflict.id, "keep_a")           # Munich retracted by a person
    rumor = say(pipeline, MUNICH, RUMORS[0])
    assert rumor.decision.action == "REJECT"
    assert "pooled" not in rumor.decision.reason


def test_a_pooled_claim_is_not_pooled_twice(pipeline, session):
    say(pipeline, BERLIN, SOURCES["hr"])
    rejected = [say(pipeline, MUNICH, rumor).claim for rumor in RUMORS[:2]]
    reopened = say(pipeline, MUNICH, RUMORS[2]).claim
    conflict = session.scalars(select(Conflict)).one()
    pipeline.resolve_conflict(conflict.id, "keep_a")           # the re-opened claim loses
    again = say(pipeline, MUNICH, SourceInput("rumor 4", "hearsay", 0.2))
    assert again.decision.action == "REJECT"
    assert all(f"#{c.id}" not in again.decision.reason for c in rejected + [reopened])


# --- opt-in automatic resolution ------------------------------------------------------

def test_resolve_dominant_evidence_policy():
    assert resolve_dominant_evidence(0.99, 0.80) == "keep_a"
    assert resolve_dominant_evidence(0.80, 0.97) == "keep_b"
    assert resolve_dominant_evidence(0.95, 0.81) is None       # lead 0.14 < 0.15
    assert resolve_dominant_evidence(0.81, 0.81) is None


@pytest.fixture()
def auto_pipeline(session, clock):
    return IngestionPipeline(session, clock=clock, auto_resolve=True)


MUNICH_X3 = [(MUNICH, SOURCES["directory"]), (MUNICH, SOURCES["wiki"]), (MUNICH, SOURCES["log"])]


def test_conflicts_stay_open_unless_auto_resolution_is_enabled(pipeline, session):
    for text, source in [(BERLIN, SOURCES["hr"])] + MUNICH_X3:
        say(pipeline, text, source)
    assert [s for _, s, _ in believed_offices(session)] == ["contested", "contested"]


def test_auto_resolution_retracts_the_dominated_side(auto_pipeline, session):
    say(auto_pipeline, BERLIN, SOURCES["hr"])
    results = [say(auto_pipeline, text, source) for text, source in MUNICH_X3]
    resolution = [f for r in results for f in r.follow_ups if f.action == "RESOLVE"]
    assert len(resolution) == 1 and resolution[0].rule == "resolve_dominant_evidence"
    assert "resolved automatically" in resolution[0].reason
    berlin = session.scalars(select(Claim).where(Claim.object_value == "Berlin")).one()
    assert berlin.status == "retracted" and berlin.retracted_at == datetime(2025, 2, 1)
    assert believed_offices(session) == [("Munich", "active", 0.993)]


@pytest.mark.parametrize("order", list(permutations(range(4))))
def test_auto_resolution_does_not_depend_on_arrival_order(order, auto_pipeline, session):
    statements = [(BERLIN, SOURCES["hr"])] + MUNICH_X3
    for step, index in enumerate(order):
        text, source = statements[index]
        say(auto_pipeline, text, source, recorded=f"2025-07-0{step + 1}")
    assert believed_offices(session) == [("Munich", "active", 0.993)]


@pytest.mark.parametrize("order", list(permutations(range(5))))
def test_auto_retracted_side_can_come_back_in_any_order(order, auto_pipeline, session):
    """Berlin may lose early, then regain enough support: the end state is the same."""
    statements = [(BERLIN, SOURCES["hr"]), (BERLIN, SOURCES["wiki"]),
                  (MUNICH, SOURCES["directory"]), (MUNICH, SOURCES["log"]),
                  (MUNICH, SOURCES["monitor"])]
    for step, index in enumerate(order):
        text, source = statements[index]
        say(auto_pipeline, text, source, recorded=f"2025-07-{step + 1:02d}")
    # Berlin 1-(0.1925)(0.24) = 0.954 against Munich 0.995: lead 0.04, stays contested.
    assert believed_offices(session) == [("Berlin", "contested", 0.479),
                                         ("Munich", "contested", 0.52)]


# --- three-way conflicts (v2, item 5a) ----------------------------------------------

CASCADE = "close_conflict_of_retracted_claim"


@pytest.fixture()
def three_way(ingest, session):
    """Three offices for Alice on the same date: three pairwise conflicts."""
    claims = [ingest(f"Alice's office is in {city}.", source, "2025-02-01").claim
              for city, source in [("Mumbai", "hr"), ("Kolkata", "directory"),
                                   ("Chennai", "wiki")]]
    by_pair = {frozenset((c.claim_a_id, c.claim_b_id)): c
               for c in session.scalars(select(Conflict))}
    m, k, c = (claim.id for claim in claims)
    return (*claims, by_pair[frozenset((m, k))], by_pair[frozenset((m, c))],
            by_pair[frozenset((k, c))])


def test_a_retracted_claim_leaves_its_other_conflicts(three_way, pipeline, session):
    mumbai, kolkata, chennai, mk, mc, kc = three_way
    log = pipeline.resolve_conflict(mk.id, "keep_b")  # Kolkata over Mumbai
    assert mumbai.status == "retracted"
    # Mumbai-Chennai is closed: Mumbai is out; Chennai did not win, it just stays.
    assert (mc.status, mc.resolution) == ("resolved", "keep_b")
    assert f"claim #{mumbai.id} was retracted" in mc.note
    assert kc.status == "open"
    assert (kolkata.status, chennai.status) == ("contested", "contested")
    assert f"also closed conflict(s) #{mc.id}" in log.reason
    [cascade] = session.scalars(select(DecisionLog).where(DecisionLog.rule == CASCADE)).all()
    assert cascade.action == "RESOLVE"
    assert cascade.affected_claim_ids == [mumbai.id, chennai.id]
    # Chennai's change is recorded against the cascade decision (record-time queries).
    assert session.scalars(select(ClaimRevision).where(
        ClaimRevision.claim_id == chennai.id,
        ClaimRevision.decision_id == cascade.id)).one().status == "contested"


def test_a_three_way_conflict_ends_with_one_believed_value(three_way, pipeline, session):
    mumbai, kolkata, chennai, mk, mc, kc = three_way
    pipeline.resolve_conflict(mk.id, "keep_b")
    pipeline.resolve_conflict(kc.id, "keep_a")
    assert [(v, s) for v, s, _ in believed_offices(session)] == [("Kolkata", "active")]
    assert session.scalars(select(Conflict).where(Conflict.status == "open")).all() == []


def test_keep_a_closes_the_loser_conflicts_too(three_way, pipeline):
    mumbai, kolkata, chennai, mk, mc, kc = three_way
    pipeline.resolve_conflict(mk.id, "keep_a")  # Mumbai over Kolkata
    assert (kc.status, kc.resolution) == ("resolved", "keep_b")  # Chennai's side kept
    assert mc.status == "open"
    assert (mumbai.status, chennai.status) == ("contested", "contested")


def test_keep_both_closes_no_other_conflict(three_way, pipeline):
    mumbai, kolkata, chennai, mk, mc, kc = three_way
    pipeline.resolve_conflict(mk.id, "keep_both")
    assert (mc.status, kc.status) == ("open", "open")


def test_a_retracted_claim_can_never_be_kept(three_way, pipeline, session):
    """Before v2 a conflict could stay open after one of its claims was retracted, and
    resolving it in that claim's favour made it active again next to the winner."""
    mumbai, kolkata, chennai, mk, mc, kc = three_way
    pipeline.resolve_conflict(mk.id, "keep_b")
    mc.status, mc.resolution, mc.resolved_at = "open", None, None  # as such a database has it
    session.flush()
    for resolution in ("keep_a", "keep_both"):
        with pytest.raises(ValueError, match="already retracted"):
            pipeline.resolve_conflict(mc.id, resolution)
    assert mumbai.status == "retracted"
    pipeline.resolve_conflict(mc.id, "keep_b")  # keeping the other side is allowed
    assert chennai.status == "contested"        # still in conflict with Kolkata


PARIS = "Alice's office is in Paris"


@pytest.mark.parametrize("order", list(permutations(range(5))))
def test_auto_resolution_of_three_values_does_not_depend_on_order(order, auto_pipeline,
                                                                   session):
    statements = [(BERLIN, SOURCES["hr"]), (PARIS, SOURCES["monitor"])] + MUNICH_X3
    for step, index in enumerate(order):
        text, source = statements[index]
        say(auto_pipeline, text, source, recorded=f"2025-07-{step + 1:02d}")
    assert [(v, s) for v, s, _ in believed_offices(session)] == [("Munich", "active")]
    assert session.scalars(select(Conflict).where(Conflict.status == "open")).all() == []


# --- one source, many messages (v2, item 5e) ------------------------------------------

def test_each_message_of_a_reused_source_keeps_its_own_time_and_ref(pipeline, session):
    def feed(text, ref, sent):
        source = SourceInput("hr feed", "api", 0.85, ref=ref, timestamp=sent)
        return pipeline.ingest(text, source, recorded_at=sent)[0]

    feed("Rita lives in Delhi.", "msg-1", "2024-01-01")
    moved = feed("Rita moved to Bengaluru.", "msg-2", "2025-02-01")
    # Before item 5e the second message took the first one's time: CONTRADICT, both
    # contested from 2024-01-01.
    assert moved.decision.action == "SUPERSEDE"
    assert moved.claim.valid_from == datetime(2025, 2, 1)
    joined = feed("Rita joined Infosys last month.", "msg-3", "2025-05-20")
    assert joined.claim.valid_from == datetime(2025, 4, 1)  # "last month" of 2025-05-20
    refs = {e.claim.object_value: e.source_ref for e in session.scalars(select(ClaimEvidence))}
    assert refs == {"Delhi": "msg-1", "Bengaluru": "msg-2", "Infosys": "msg-3"}
    assert len(session.scalars(select(Source)).all()) == 1  # still one source


def test_a_plain_name_does_not_inherit_an_earlier_message_time(pipeline):
    pipeline.ingest("Rita lives in Delhi.",
                    SourceInput("hr feed", "api", 0.85, timestamp="2024-01-01"),
                    recorded_at="2024-01-01")
    [moved] = pipeline.ingest("Rita moved to Bengaluru.", "hr feed", recorded_at="2025-02-01")
    assert moved.decision.action == "SUPERSEDE"
    assert moved.claim.valid_from == datetime(2025, 2, 1)  # the record time, not 2024


# --- audit fix 4: copied evidence keeps every field ----------------------------------------

EVIDENCE_FIELDS = ("source_id", "raw_text", "extraction_confidence", "event_time",
                   "recorded_at", "extraction_method", "hedged", "span_start", "span_end",
                   "source_ref")


def evidence_fields(claim):
    return sorted(tuple(getattr(e, f) for f in EVIDENCE_FIELDS) for e in claim.evidence)


def test_a_resumed_continuation_keeps_the_ref_and_method_of_its_evidence(pipeline, session):
    pipeline.ingest("Server A uses Python 3.10.", SourceInput("deploy", "log", ref="release/7"),
                    event_time="2025-01-15", recorded_at="2025-01-15")
    original = session.scalars(select(Claim)).one()
    before = evidence_fields(original)
    assert [(e.source_ref, e.extraction_method) for e in original.evidence] == [
        ("release/7", "rule")]
    pipeline.ingest("Server A briefly ran Python 3.11 in April 2025.",
                    SourceInput("deploy", "log", ref="release/9"), recorded_at="2025-07-01")
    [continuation] = session.scalars(select(Claim).where(
        Claim.object_value == "3.10", Claim.id != original.id)).all()
    assert str(continuation.valid_from) == "2025-05-01 00:00:00"
    assert evidence_fields(continuation) == before


def test_pooled_support_copies_keep_the_ref_method_and_hedged_flag(pipeline, session):
    say(pipeline, BERLIN, SOURCES["hr"])
    # Hedged hearsay is 0.2 x 0.6 = 0.12 each; five pool to 1 - 0.88^5 = 0.47.
    rumors = [SourceInput(f"rumor {i}", "hearsay", 0.2, ref=f"chat/{i}") for i in range(1, 6)]
    results = [say(pipeline, "I heard " + MUNICH, rumor) for rumor in rumors]
    assert [r.decision.action for r in results] == ["REJECT"] * 4 + ["CONTRADICT"]
    reopened = results[-1].claim
    copied = [row for r in results[:-1] for row in evidence_fields(r.claim)]
    assert set(copied) <= set(evidence_fields(reopened))
    assert {(e.source_ref, e.extraction_method, e.hedged) for e in reopened.evidence} == {
        (f"chat/{i}", "rule", True) for i in range(1, 6)}
