"""Every segment of an input gets a traceable outcome; nothing is dropped silently.

A segment is one sentence. A segment that yields no claim is logged as UNPARSED with
its own text, so it can be audited and retried.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from memorymesh.agent.tools import MemoryTools
from memorymesh.api.main import create_app
from memorymesh.core.models import Claim, DecisionLog
from memorymesh.core.timeutil import FixedClock
from memorymesh.engine.pipeline import AMBIGUOUS_RULE, UNPARSED_RULE, outcome_of
from memorymesh.api.serializers import ingest_response
from memorymesh.engine.pipeline import IngestionPipeline
from memorymesh.extraction.base import (
    AMBIGUOUS, UNPARSED, ExtractedClaim, Segment, extract_segments,
)
from memorymesh.extraction.llm import LLMExtractor, clause_of, mentions
from memorymesh.extraction.rule_based import RuleBasedExtractor

from tests.conftest import SOURCES

MIXED = ("Vega uses Python 3.12. Maya has strong opinions about frontend frameworks. "
         "She moved to Pune.")


# --- segments ----------------------------------------------------------------------

def test_segments_keep_their_exact_place_in_the_text():
    text = "  Vega uses Python 3.12.   Nobody knows what this means!  She moved to Pune. "
    segments = RuleBasedExtractor().extract_segments(text)
    assert [s.text for s in segments] == [
        "Vega uses Python 3.12.", "Nobody knows what this means!", "She moved to Pune."]
    assert all(text[s.start:s.end] == s.text for s in segments)
    assert [s.problem for s in segments] == [None, UNPARSED, AMBIGUOUS]
    assert [len(s.claims) for s in segments] == [1, 0, 0]
    assert "She" in segments[2].detail


def test_blank_text_is_still_one_unparsed_segment():
    [segment] = extract_segments(RuleBasedExtractor(), "   ")
    assert segment.problem == UNPARSED and segment.claims == []


def test_pronoun_subjects_are_ambiguous_but_named_subjects_are_not():
    extractor = RuleBasedExtractor()
    for text in ("It runs Python 3.11.", "They moved to the Paris office.", "He speaks Hindi."):
        [segment] = extractor.extract_segments(text)
        assert segment.problem == AMBIGUOUS and segment.claims == [], text
    [segment] = extractor.extract_segments("Ithaca runs Python 3.11.")
    assert segment.problem is None and segment.claims[0].subject == "Ithaca"


class EmptyLLM:
    def complete_json(self, system, user):
        return {"claims": []}


def test_llm_extractor_falls_back_per_sentence_when_it_finds_nothing():
    segments = extract_segments(LLMExtractor(EmptyLLM()), MIXED)
    assert [s.problem for s in segments] == [None, UNPARSED, AMBIGUOUS]


class ScriptedLLM:
    """Answers every request with the given claims (subject, predicate, value)."""

    def __init__(self, *claims):
        self.claims = claims

    def complete_json(self, system, user):
        return {"claims": [{"subject": s, "subject_type": "thing", "predicate": p, "object": v}
                           for s, p, v in self.claims]}


TERN = ("Tern", "uses_python_version", "3.12")


def test_llm_claims_go_to_the_clause_that_states_them():
    llm = ScriptedLLM(TERN, ("Ada", "lives_in", "Bern"))
    segments = extract_segments(LLMExtractor(llm), "Tern uses Python 3.12. Ada is settled in Bern.")
    assert [s.text for s in segments] == ["Tern uses Python 3.12.", "Ada is settled in Bern."]
    assert [[(c.subject, c.method) for c in s.claims] for s in segments] == [
        [("Tern", "llm")], [("Ada", "llm")]]
    assert [s.problem for s in segments] == [None, None]


def test_a_clause_the_model_skipped_is_read_by_the_rules():
    extractor = LLMExtractor(ScriptedLLM(TERN))
    text = "Tern uses Python 3.12. Ada lives in Bern."
    segments = extract_segments(extractor, text)
    assert [[(c.subject, c.object_value, c.method) for c in s.claims] for s in segments] == [
        [("Tern", "3.12", "llm")], [("Ada", "Bern", "fallback")]]
    assert [(c.subject, c.method) for c in extractor.extract(text)] == [
        ("Tern", "llm"), ("Ada", "fallback")]


def test_a_clause_neither_can_read_is_reported_not_understood(session, clock):
    pipeline = IngestionPipeline(session, clock=clock, extractor=LLMExtractor(ScriptedLLM(TERN)))
    results = pipeline.ingest("Tern uses Python 3.12. Ada is settled in Bern.", SOURCES["wiki"],
                              event_time="2025-03-01")
    assert [(r.outcome, r.segment.text) for r in results] == [
        ("accepted", "Tern uses Python 3.12."), ("unparsed", "Ada is settled in Bern.")]
    summary = ingest_response(results).summary
    assert (summary.partial, summary.extraction, summary.not_understood) == (True, "partial", 1)
    assert summary.retry_decision_ids == [results[1].decision.id]


def test_clause_of_prefers_the_value_then_the_subject_then_the_first_clause():
    segments = [Segment("Maya joined Acme.", 0, 17), Segment("She moved to Pune.", 18, 36)]
    def claim(subject, value):
        return ExtractedClaim(subject=subject, predicate="p", object_value=value)
    assert clause_of(claim("Maya", "Pune"), segments) == 1   # the value, not the subject
    assert clause_of(claim("Maya", "Acme Corp"), segments) == 0  # the subject
    assert clause_of(claim("Zed", "Oslo"), segments) == 0    # nothing named: the first


def test_mentions_matches_whole_words_only():
    assert mentions("Tern uses Python 3.12.", "3.12") and mentions("ADA lives here", "Ada")
    assert not mentions("Tern uses Python 3.12.", "3.1")
    assert not mentions("Adams lives here", "Ada") and not mentions("Nevada office", "Ada")
    assert not mentions("anything", " ")


# --- outcomes in the pipeline ------------------------------------------------------------

def test_mixed_input_logs_one_row_per_segment(pipeline, session):
    results = pipeline.ingest(MIXED, SOURCES["wiki"], event_time="2025-03-01")
    assert [r.outcome for r in results] == ["accepted", "unparsed", "ambiguous"]
    assert [(r.segment.index, r.segment.of) for r in results] == [(1, 3), (2, 3), (3, 3)]
    assert all(MIXED[r.segment.start:r.segment.end] == r.segment.text for r in results)

    logs = session.scalars(select(DecisionLog).order_by(DecisionLog.id)).all()
    assert [(log.action, log.rule) for log in logs] == [
        ("ADD", "add_new"), ("UNPARSED", UNPARSED_RULE), ("UNPARSED", AMBIGUOUS_RULE)]
    assert logs[1].input_text == "Maya has strong opinions about frontend frameworks."
    assert logs[2].input_text == "She moved to Pune."
    assert "segment 2 of 3" in logs[1].reason and "nothing was stored" in logs[1].reason
    assert [c.object_value for c in session.scalars(select(Claim))] == ["3.12"]


@pytest.mark.parametrize("action, rule, outcome", [
    ("ADD", "add_new", "accepted"), ("REFINE", "refine_more_specific", "accepted"),
    ("COEXIST", "coexist_multi_valued", "accepted"),
    ("CORROBORATE", "corroborate_same_value", "corroborated"),
    ("SUPERSEDE", "supersede_or_retroactive", "superseded"),
    ("RETROACTIVE_INSERT", "supersede_or_retroactive", "superseded"),
    ("REJECT", "reject_low_credibility", "rejected"),
    ("CONTRADICT", "contradict_same_period", "disputed"),
    ("UNPARSED", UNPARSED_RULE, "unparsed"), ("UNPARSED", AMBIGUOUS_RULE, "ambiguous"),
    ("CONTRADICT", "contradict_hedged_challenge", "disputed"),
    ("END", "end_negated_claim", "ended"), ("END", "negation_nothing_to_close", "nothing_to_close"),
    ("END", "negation_not_applied", "rejected"),
])
def test_every_decision_maps_to_an_outcome(action, rule, outcome):
    assert outcome_of(DecisionLog(action=action, rule=rule)) == outcome


def test_outcomes_over_a_realistic_sequence(ingest):
    assert ingest("Server A uses Python 3.10.", "wiki", "2025-01-15").outcome == "accepted"
    assert ingest("Server A uses Python 3.10.", "monitor", "2025-01-15").outcome == "corroborated"
    assert ingest("Server A migrated to Python 3.12.", "log", "2025-06-01").outcome == "superseded"
    assert ingest("I heard Server A runs Python 2.7.", "rumor", "2025-07-01").outcome == "rejected"
    ingest("Alice's office is in Berlin.", "hr", "2025-02-01")
    assert ingest("Alice's office is in Munich.", "directory",
                  "2025-02-01").outcome == "disputed"


# --- retry -------------------------------------------------------------------------------

def test_retry_with_edited_text_stores_the_claim_and_keeps_the_original_row(pipeline, session,
                                                                              clock):
    first = pipeline.ingest("Server B is on version three point eleven of Python.",
                            SOURCES["wiki"], recorded_at="2025-02-01")[0]
    assert first.outcome == "unparsed"
    original_reason = first.decision.reason
    clock.set("2025-03-01")
    [retried] = pipeline.retry_unparsed(first.decision.id, text="Server B uses Python 3.11.")
    assert retried.outcome == "accepted" and retried.claim.object_value == "3.11"
    assert f"retry of unparsed decision #{first.decision.id}" in retried.decision.reason
    # Valid from when it was first said; recorded when the system actually learned it.
    assert str(retried.claim.valid_from) == "2025-02-01 00:00:00"
    assert str(retried.decision.recorded_at) == "2025-03-01 00:00:00"
    assert retried.claim.source.name == "ops wiki"
    session.expire_all()
    kept = session.get(DecisionLog, first.decision.id)
    assert kept.action == "UNPARSED" and kept.reason == original_reason


def test_retry_refuses_rows_that_are_not_unparsed(pipeline):
    added = pipeline.ingest("Server C uses Python 3.9.", SOURCES["wiki"])[0]
    with pytest.raises(ValueError):
        pipeline.retry_unparsed(added.decision.id)
    with pytest.raises(LookupError):
        pipeline.retry_unparsed(9999)


def test_retry_without_new_text_that_still_fails_is_logged_again(pipeline, session):
    first = pipeline.ingest("Gibberish without a pattern.", SOURCES["wiki"])[0]
    [again] = pipeline.retry_unparsed(first.decision.id)
    assert again.outcome == "unparsed" and again.decision.id != first.decision.id
    assert len(session.scalars(select(DecisionLog)).all()) == 2


# --- API and agent -------------------------------------------------------------------------

@pytest.fixture()
def client(monkeypatch):
    for name in ("MEMORYMESH_EXTRACTOR", "MEMORYMESH_JUDGE", "MEMORYMESH_EMBEDDINGS"):
        monkeypatch.delenv(name, raising=False)
    app = create_app("sqlite://", clock=FixedClock("2025-09-01"))
    with TestClient(app) as client:
        yield client
    app.state.engine.dispose()


def test_api_reports_partial_success_and_retries(client):
    body = {"text": MIXED, "source": {"name": "notes", "kind": "document"}}
    response = client.post("/ingest", json=body).json()
    assert [r["outcome"] for r in response["results"]] == ["accepted", "unparsed", "ambiguous"]
    assert response["results"][1]["segment"] == {
        "index": 2, "of": 3, "start": 23, "end": 74,
        "text": "Maya has strong opinions about frontend frameworks."}
    summary = response["summary"]
    assert summary["segments"] == 3 and summary["understood"] == 1
    assert summary["not_understood"] == 2 and summary["partial"] is True
    assert summary["extraction"] == "partial"
    assert [r["extraction_method"] for r in response["results"]] == ["rule", "failed", "failed"]
    assert summary["outcomes"] == {"accepted": 1, "unparsed": 1, "ambiguous": 1}
    unparsed_id, ambiguous_id = summary["retry_decision_ids"]

    retried = client.post(f"/ingest/retry/{ambiguous_id}",
                          json={"text": "Maya moved to the Pune office."}).json()
    assert retried["results"][0]["outcome"] == "accepted"
    assert retried["summary"]["partial"] is False
    accepted_id = response["results"][0]["decision"]["id"]
    assert client.post(f"/ingest/retry/{accepted_id}").status_code == 409
    assert client.post("/ingest/retry/9999").status_code == 404
    unparsed_rows = [d for d in client.get("/decisions").json() if d["action"] == "UNPARSED"]
    assert {d["id"] for d in unparsed_rows} == {unparsed_id, ambiguous_id}


def test_api_single_unparsed_statement_is_not_partial(client):
    body = {"text": "Nothing to see here.", "source": {"name": "notes", "kind": "document"}}
    summary = client.post("/ingest", json=body).json()["summary"]
    assert summary["not_understood"] == 1 and summary["partial"] is False
    assert summary["extraction"] == "failed"


def test_batch_counts_segments_per_statement(client):
    items = [{"text": "Server A uses Python 3.10. Unclear words.", "source": {"name": "a"}},
             {"text": "Server B uses Python 3.11.", "source": {"name": "b"}}]
    summary = client.post("/ingest/batch", json={"items": items}).json()["summary"]
    assert (summary["segments"], summary["understood"], summary["not_understood"]) == (3, 2, 1)


def test_agent_remember_lists_what_it_did_not_understand(session, clock):
    result = MemoryTools(session, clock=clock).remember(MIXED, source="notes", kind="document")
    assert [d["outcome"] for d in result["decisions"]] == ["accepted", "unparsed", "ambiguous"]
    assert result["not_understood"] == ["Maya has strong opinions about frontend frameworks.",
                                        "She moved to Pune."]
    assert result["partial"] is True


def test_negation_with_nothing_to_close_counts_as_understood(client):
    body = {"text": "Server Q no longer uses Python 3.9.", "source": {"name": "notes"}}
    response = client.post("/ingest", json=body).json()
    [result] = response["results"]
    assert result["outcome"] == "nothing_to_close" and result["claim_id"] is None
    summary = response["summary"]
    assert (summary["understood"], summary["not_understood"]) == (1, 0)
    assert summary["extraction"] == "complete" and summary["retry_decision_ids"] == []
    assert result["decision"]["new_claim_id"] is None
    assert [n for n in client.get("/graph").json()["nodes"] if n["data"]["kind"] == "claim"] == []


def test_agent_does_not_list_a_negation_as_not_understood(session, clock):
    tools = MemoryTools(session, clock=clock)
    result = tools.remember("Server Q no longer uses Python 3.9.", source="notes")
    assert [d["outcome"] for d in result["decisions"]] == ["nothing_to_close"]
    assert result["not_understood"] == [] and result["partial"] is False


# --- audit fix 3: a retry restores the failed call's envelope ----------------------------

def _failed_staging_doc(pipeline):
    """An unparsed log line dated January 2024, staging scope, feed ref doc7, recorded
    on 1 May 2026, with a condition."""
    from memorymesh.engine.pipeline import SourceInput
    from memorymesh.extraction.base import DependencyCondition
    [first] = pipeline.ingest(
        "Server Q is humming along on the new runtime.",
        SourceInput(name="feed", kind="log", ref="doc7"),
        event_time="2024-01-15", recorded_at="2026-05-01", context={"environment": "staging"},
        depends_on=[DependencyCondition("uses_postgres_version", ">=", "14", "Orders DB")])
    assert first.outcome == "unparsed"
    return first


def test_retry_keeps_the_scope_ref_and_start_of_the_failed_segment(pipeline, clock):
    first = _failed_staging_doc(pipeline)
    clock.set("2026-06-01")
    [retried] = pipeline.retry_unparsed(first.decision.id, "Server Q runs Python 3.12.")
    claim = retried.claim
    assert claim.context == {"environment": "staging"}
    assert [e.source_ref for e in claim.evidence] == ["doc7"]
    assert str(claim.valid_from) == "2024-01-15 00:00:00"
    assert [(d.on_predicate, d.operator, d.value)
            for d in pipeline.dependencies.dependencies_of(claim.id)] == [
        ("uses_postgres_version", ">=", "14")]
    # Recorded when the system learned it; the first record time is named in the reason.
    assert str(claim.recorded_at) == "2026-06-01 00:00:00"
    assert "(first recorded 2026-05-01)" in retried.decision.reason


def test_the_failed_row_keeps_the_whole_envelope(pipeline, session):
    first = _failed_staging_doc(pipeline)
    session.expire_all()
    envelope = session.get(DecisionLog, first.decision.id).envelope
    assert envelope == {
        "context": {"environment": "staging"}, "event_time": "2024-01-15T00:00:00",
        "valid_to": None, "message_time": None, "source_ref": "doc7",
        "recorded_at": "2026-05-01T00:00:00",
        "depends_on": [{"predicate": "uses_postgres_version", "operator": ">=", "value": "14",
                        "entity": "Orders DB"}]}


def test_a_caller_can_override_the_restored_scope_start_and_record_time(pipeline):
    first = _failed_staging_doc(pipeline)
    [retried] = pipeline.retry_unparsed(
        first.decision.id, "Server Q runs Python 3.12.", event_time="2024-03-01",
        context={"environment": "production"}, recorded_at="2026-05-02")
    claim = retried.claim
    assert claim.context == {"environment": "production"}
    assert str(claim.valid_from) == "2024-03-01 00:00:00"
    assert str(claim.recorded_at) == "2026-05-02 00:00:00"
    assert [e.source_ref for e in claim.evidence] == ["doc7"]


def test_a_row_logged_before_the_envelope_existed_keeps_the_old_defaults(pipeline, session,
                                                                         clock):
    first = pipeline.ingest("Server B is on version three point eleven of Python.",
                            SOURCES["wiki"], recorded_at="2025-02-01")[0]
    first.decision.envelope = None
    session.flush()
    clock.set("2025-03-01")
    [retried] = pipeline.retry_unparsed(first.decision.id, text="Server B uses Python 3.11.")
    assert str(retried.claim.valid_from) == "2025-02-01 00:00:00"
    assert str(retried.claim.recorded_at) == "2025-03-01 00:00:00"


def test_api_retry_restores_the_scope_and_ref(client):
    body = {"text": "Server Q is humming along on the new runtime.",
            "source": {"name": "feed", "kind": "log", "ref": "doc7"},
            "event_time": "2024-01-15T00:00:00", "context": {"environment": "staging"}}
    failed = client.post("/ingest", json=body).json()["results"][0]
    assert failed["outcome"] == "unparsed"
    retried = client.post(f"/ingest/retry/{failed['decision']['id']}",
                          json={"text": "Server Q runs Python 3.12."}).json()["results"][0]
    claim = client.get(f"/claims/{retried['decision']['new_claim_id']}").json()
    assert claim["claim"]["context"] == {"environment": "staging"}
    assert claim["claim"]["valid_from"] == "2024-01-15T00:00:00"
    assert [e["source_ref"] for e in claim["evidence"]] == ["doc7"]
