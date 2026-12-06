"""Negated and hedged statements (v2, item 3).

A negation ("no longer uses Python 3.9") is never stored as a fact: it closes the claim
it denies (END), or it is logged with no change. A hedged statement ("maybe ...") that
conflicts with a firmer claim is disputed, never a replacement.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import func, select

from memorymesh.core.models import Claim, ClaimRevision, ClaimStatus, DecisionLog
from memorymesh.core.predicates import REGISTRY
from memorymesh.engine.conflict import ConflictEngine
from memorymesh.engine.types import Candidate, RuleContext
from memorymesh.extraction.base import DependencyCondition


def count(session, model) -> int:
    return session.scalar(select(func.count()).select_from(model))


# --- the slot a person's residence goes into (D5) -------------------------------

def test_rita_based_in_then_maybe_moved_lands_in_the_same_slot(ingest, session):
    """Required by the v2 brief: both statements are about where Rita lives."""
    first = ingest("Rita is based in Delhi.", "wiki", "2025-01-01")
    second = ingest("Maybe Rita has moved to Bengaluru.", "wiki", "2025-06-01")
    assert first.claim.predicate == second.claim.predicate == "lives_in"
    assert first.claim.context_key == second.claim.context_key
    # Hedged against a firmer claim: disputed, not a replacement.
    assert second.decision.action == "CONTRADICT"
    assert second.decision.rule == "contradict_hedged_challenge"
    assert second.outcome == "disputed"
    assert first.claim.status == ClaimStatus.CONTESTED.value
    assert first.claim.valid_to is None  # Delhi was not closed


# --- negation: END ----------------------------------------------------------------

def test_negation_closes_the_claim_it_denies(ingest, session, timeline):
    base = ingest("Server A uses Python 3.9.", "wiki", "2025-01-01").claim
    claims_before = count(session, Claim)
    revisions_before = count(session, ClaimRevision)
    result = ingest("Server A no longer uses Python 3.9.", "log", "2025-06-01")

    assert result.decision.action == "END" and result.decision.rule == "end_negated_claim"
    assert result.outcome == "ended"
    assert result.decision.new_claim_id is None
    assert result.decision.affected_claim_ids == [base.id]
    assert count(session, Claim) == claims_before          # nothing new was stored
    assert count(session, ClaimRevision) == revisions_before + 1  # the closing is recorded
    assert timeline() == [("3.9", "2025-01-01", "2025-06-01", "active")]


def test_negation_with_nothing_to_close_stores_nothing(ingest, session):
    result = ingest("Server Q no longer uses Python 3.9.", "log", "2025-06-01")
    assert result.decision.action == "END"
    assert result.decision.rule == "negation_nothing_to_close"
    assert result.outcome == "nothing_to_close"
    assert result.decision.reason.startswith("negated, nothing to close")
    assert result.claim is None
    assert count(session, Claim) == 0  # never stored as a positive fact
    assert count(session, DecisionLog) == 1


def test_negation_of_another_value_closes_nothing(ingest, timeline):
    ingest("Server A uses Python 3.10.", "wiki", "2025-01-01")
    result = ingest("Server A no longer uses Python 3.9.", "log", "2025-06-01")
    assert result.decision.rule == "negation_nothing_to_close"
    assert timeline() == [("3.10", "2025-01-01", "now", "active")]


def test_negation_without_a_value_closes_whatever_holds(ingest, timeline):
    ingest("Server T uses Postgres 14.", "wiki", "2025-01-01")
    result = ingest("Server T doesn't use Postgres anymore.", "log", "2025-06-01")
    assert result.decision.rule == "end_negated_claim"
    assert timeline("Server T", "uses_postgres_version") == [
        ("14", "2025-01-01", "2025-06-01", "active")]


def test_negation_dated_on_the_claims_first_day_closes_nothing(ingest, timeline):
    ingest("Server A uses Python 3.9.", "wiki", "2025-06-01")
    result = ingest("Server A no longer uses Python 3.9.", "log", "2025-06-01")
    assert result.decision.rule == "negation_nothing_to_close"
    assert "same date" in result.decision.reason
    assert timeline() == [("3.9", "2025-06-01", "now", "active")]


def test_hedged_negation_does_not_close_a_firm_claim(ingest, timeline):
    ingest("Server A uses Python 3.9.", "wiki", "2025-01-01")
    result = ingest("Maybe Server A no longer uses Python 3.9.", "wiki", "2025-06-01")
    assert result.decision.rule == "negation_not_applied"
    assert result.outcome == "rejected"
    assert "uncertainty" in result.decision.reason
    assert timeline() == [("3.9", "2025-01-01", "now", "active")]


def test_weak_negation_does_not_close_an_established_claim(ingest, timeline):
    ingest("Server A uses Python 3.9.", "log", "2025-01-01")        # 0.855
    result = ingest("Server A no longer uses Python 3.9.", "rumor", "2025-06-01")  # 0.19
    assert result.decision.rule == "negation_not_applied"
    assert "effective confidence" in result.decision.reason
    assert timeline() == [("3.9", "2025-01-01", "now", "active")]


def test_left_company_ends_employment(ingest, timeline):
    ingest("Zoya works at Flipkart.", "hr", "2025-01-01")
    result = ingest("Zoya left Flipkart.", "hr", "2025-06-01")
    assert result.outcome == "ended"
    assert timeline("Zoya", "works_at") == [("Flipkart", "2025-01-01", "2025-06-01", "active")]


def test_ending_a_claim_makes_its_dependents_stale(ingest):
    ingest("Server A uses Python 3.9.", "wiki", "2025-01-01")
    job = ingest(
        "Server A's batch job is nightly-export.", "wiki", "2025-02-01",
        depends_on=[DependencyCondition("uses_python_version", "==", "3.9")],
    ).claim
    assert job.is_stale is False
    result = ingest("Server A no longer uses Python 3.9.", "log", "2025-06-01")
    assert job.is_stale is True and "no current value" in job.stale_reason
    assert [f.action for f in result.follow_ups] == ["MARK_STALE"]


def test_negation_then_new_value_in_one_sentence(ingest, pipeline, timeline):
    ingest("Server R uses Python 3.9.", "wiki", "2025-01-01")
    results = pipeline.ingest("Server R no longer uses Python 3.9; it now runs 3.11.",
                              "deploy log", event_time="2025-06-01", recorded_at="2025-06-01")
    assert [r.outcome for r in results] == ["ended", "accepted"]
    assert timeline("Server R") == [("3.9", "2025-01-01", "2025-06-01", "active"),
                                    ("3.11", "2025-06-01", "now", "active")]


def test_timeless_fact_is_not_ended_by_a_negation():
    """Pure rule check: born_in does not change over time, so it cannot stop holding."""
    existing = Claim(
        id=3, subject_entity_id=1, predicate="born_in", object_value="Pune",
        object_type="string", raw_text="Ajay was born in Pune.", context={}, context_key="",
        valid_from=datetime(2025, 1, 1), valid_to=None, recorded_at=datetime(2025, 1, 1),
        status="active", confidence=0.76, source_id=1,
    )
    candidate = Candidate(
        subject_id=1, subject_name="Ajay", predicate="born_in", value="Pune", context={},
        context_key="", valid_from=datetime(2025, 6, 1), valid_to=None, strength=0.76,
        source_name="wiki", raw_text="Ajay was not born in Pune.", negated=True,
    )
    decision = ConflictEngine().decide(
        RuleContext(candidate, REGISTRY.get("born_in"), slot=[existing]))
    assert decision.action.value == "END" and decision.rule == "negation_not_applied"
    assert "does not change over time" in decision.reason


# --- hedging: contradict_hedged_challenge --------------------------------------------

def test_hedged_change_against_firm_claim_is_disputed_not_superseded(ingest, timeline):
    ingest("Server A uses Python 3.10.", "wiki", "2025-01-01")
    result = ingest("Server A might be running Python 3.12.", "wiki", "2025-06-01")
    assert result.decision.action == "CONTRADICT"
    assert result.decision.rule == "contradict_hedged_challenge"
    assert {v for v, *_ in timeline()} == {"3.10", "3.12"}
    assert all(status == "contested" for *_, status in timeline())


def test_firm_change_still_supersedes(ingest, timeline):
    ingest("Server A uses Python 3.10.", "wiki", "2025-01-01")
    result = ingest("Server A migrated to Python 3.12.", "wiki", "2025-06-01")
    assert result.decision.action == "SUPERSEDE"


def test_hedged_statement_can_replace_an_equally_hedged_claim(ingest, timeline):
    """The rule is about a hedge against a firmer claim; two hedges compete normally."""
    ingest("Maybe Server A runs Python 3.10.", "wiki", "2025-01-01")
    result = ingest("Maybe Server A runs Python 3.12.", "wiki", "2025-06-01")
    assert result.decision.rule != "contradict_hedged_challenge"
    assert result.decision.action == "SUPERSEDE"


def test_hedged_rule_ignores_multi_valued_predicates(ingest):
    ingest("Jai speaks Hindi.", "wiki", "2025-01-01")
    result = ingest("Jai probably speaks Marathi.", "wiki", "2025-06-01")
    assert result.decision.action == "COEXIST"


def test_hedged_claim_with_nothing_to_conflict_is_added(ingest):
    result = ingest("Maybe Rita is based in Bengaluru.", "wiki", "2025-06-01")
    assert result.decision.action == "ADD"
    [evidence] = result.claim.evidence
    assert evidence.hedged is True
    assert evidence.extraction_confidence < 0.95  # hedged statements count for less


# --- evidence records how each claim was extracted ---------------------------------

def test_evidence_records_method_hedge_and_source_span(pipeline):
    text = "Server Y runs Python 3.11 and Postgres 14. Maybe Rita lives in Pune."
    results = pipeline.ingest(text, "wiki", event_time="2025-06-01",
                              recorded_at="2025-06-01")
    rows = [(r.claim.predicate, r.claim.evidence[0]) for r in results]
    assert [p for p, _ in rows] == ["uses_python_version", "uses_postgres_version", "lives_in"]
    assert all(e.extraction_method == "rule" for _, e in rows)
    assert [e.hedged for _, e in rows] == [False, False, True]
    for _, evidence in rows:
        assert 0 <= evidence.span_start < evidence.span_end <= len(text)
    assert "Rita lives in Pune" in text[rows[2][1].span_start:rows[2][1].span_end]
    assert [r.method for r in results] == ["rule", "rule", "rule"]


# --- "never" and first person (v2, item 3 follow-up) ---------------------------------

def test_never_with_nothing_to_close_stores_nothing(ingest, session):
    result = ingest("I've never lived in Chennai.", "wiki", "2025-06-01")
    assert result.decision.rule == "negation_nothing_to_close"
    assert result.claim is None
    assert count(session, Claim) == 0  # not stored as "user lives in Chennai"


def test_never_does_not_close_a_claim_that_says_it_held(ingest, timeline):
    """Closing it would say it held until today, which "never" denies: logged instead."""
    ingest("Kiran works at Infosys.", "hr", "2025-01-01")
    result = ingest("Kiran has never worked at Infosys.", "hr", "2025-06-01")
    assert result.decision.action == "END"
    assert result.decision.rule == "negation_not_applied"
    assert "never held" in result.decision.reason
    assert result.outcome == "rejected"
    assert timeline("Kiran", "works_at") == [("Infosys", "2025-01-01", "now", "active")]


def test_never_is_checked_against_a_past_claim_too(ingest, timeline):
    ingest("Kiran works at Infosys.", "hr", "2025-01-01")
    ingest("Kiran no longer works at Infosys.", "hr", "2025-03-01")
    result = ingest("Kiran has never worked at Infosys.", "hr", "2025-06-01")
    assert result.decision.rule == "negation_not_applied"
    assert timeline("Kiran", "works_at") == [("Infosys", "2025-01-01", "2025-03-01", "active")]


def test_first_person_statements_share_one_user_entity(ingest):
    first = ingest("I live in Pune.", "wiki", "2025-01-01")
    second = ingest("I moved to Mumbai.", "wiki", "2025-06-01")
    assert first.claim.subject.canonical_name == "user"
    assert second.claim.subject_entity_id == first.claim.subject_entity_id
    assert second.decision.action == "SUPERSEDE"
