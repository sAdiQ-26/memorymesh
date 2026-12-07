"""Retrieval: current truth, as-of queries on both time axes, history, ranking, NL parsing."""

from __future__ import annotations

from datetime import datetime

import pytest
from sqlalchemy import select

from memorymesh.core.models import Claim, ClaimRevision, DecisionLog
from memorymesh.retrieval import embeddings, ranking
from memorymesh.retrieval.embeddings import HashingEmbedder
from memorymesh.retrieval.nl_parser import find_predicate, find_subject, parse_question
from memorymesh.retrieval.query import QueryService

PY = "uses_python_version"
NAMES = {"Server A": ["server-a", "srv-a"], "Orders DB": [], "Alice": [], "Bob": []}
REFERENCE = datetime(2025, 9, 1)


@pytest.fixture()
def query(session, clock):
    return QueryService(session, clock=clock)


@pytest.fixture()
def canonical(ingest):
    """The canonical example: 3.10 from January, 3.12 from June."""
    ingest("Server A uses Python 3.10.", "wiki", "2025-01-15")
    ingest("Server A migrated to Python 3.12.", "log", "2025-06-01")


# --- current truth and valid time ------------------------------------------------

def test_current_truth_returns_latest_value_with_full_detail(canonical, query):
    result = query.get("Server A", PY)
    assert result.found
    top = result.answer
    assert (top.value, top.status) == ("3.12", "active")
    assert top.valid_from == datetime(2025, 6, 1) and top.valid_to is None
    assert [s.name for s in top.sources] == ["deploy log"]
    assert 0 < top.confidence < top.stored_confidence  # time decay applied at read time
    assert result.open_conflicts == [] and result.alternatives == []


def test_as_of_valid_time_returns_the_value_that_held_then(canonical, query):
    result = query.get("Server A", PY, as_of_valid_time="2025-03-01")
    assert result.answer.value == "3.10"
    assert result.answer.status == "superseded"
    assert result.answer.valid_to == datetime(2025, 6, 1)


def test_validity_window_is_half_open(canonical, query):
    assert query.get("Server A", PY, as_of_valid_time="2025-05-31").answer.value == "3.10"
    assert query.get("Server A", PY, as_of_valid_time="2025-06-01").answer.value == "3.12"


def test_no_answer_before_the_first_claim(canonical, query):
    result = query.get("Server A", PY, as_of_valid_time="2024-12-01")
    assert not result.found and result.answer is None
    assert "No memory" in result.text


def test_unknown_subject_and_alias_lookup(canonical, query, pipeline):
    assert not query.get("Server Z", PY).found
    pipeline.entities.upsert("Server A", aliases=["srv-a"])
    assert query.get("srv-a", PY).answer.value == "3.12"


def test_superseded_claims_do_not_decay(canonical, query):
    """A closed window is a statement about the past; its confidence is not decayed."""
    top = query.get("Server A", PY, as_of_valid_time="2025-03-01").answer
    assert top.confidence == pytest.approx(top.stored_confidence)


# --- record time (bitemporal) ----------------------------------------------------

def test_as_of_record_time_ignores_what_was_learned_later(canonical, query):
    result = query.get("Server A", PY, as_of_record_time="2025-05-01")
    assert (result.answer.value, result.answer.status) == ("3.10", "active")
    assert result.answer.valid_to is None  # on May 1 nobody knew it would end in June


def test_retroactive_insert_changes_valid_time_answer_but_not_past_belief(canonical, ingest, query):
    ingest("Server A briefly ran Python 3.11 in April 2025.", "log", recorded_at="2025-07-10")
    # With today's knowledge, April 15 was 3.11.
    assert query.get("Server A", PY, as_of_valid_time="2025-04-15").answer.value == "3.11"
    # What we believed on June 15 about April 15: still 3.10, the log had not arrived.
    earlier = query.get("Server A", PY, as_of_valid_time="2025-04-15",
                        as_of_record_time="2025-06-15")
    assert earlier.answer.value == "3.10"
    assert earlier.answer.valid_to == datetime(2025, 6, 1)
    # After the bounded insert the original value resumes until the upgrade.
    assert query.get("Server A", PY, as_of_valid_time="2025-05-15").answer.value == "3.10"


def test_record_time_before_anything_was_known(canonical, query):
    assert not query.get("Server A", PY, as_of_record_time="2025-01-01").found


@pytest.fixture()
def vega_replayed_out_of_order(ingest):
    """Written first: 3.10 from 1 January, recorded 1 March. Written second, backdated:
    3.12 from 1 February, recorded 1 February. Its revision closing 3.10 is therefore
    stamped 1 February, earlier than 3.10's own first revision (audit fix 7)."""
    ingest("Vega runs Python 3.10.", "wiki", "2025-01-01", recorded_at="2025-03-01")
    ingest("Vega runs Python 3.12.", "wiki", "2025-02-01")


@pytest.mark.parametrize("cutoff", ["2025-03-15", "2025-04-01"])
def test_out_of_order_replay_uses_the_last_revision_written(
        vega_replayed_out_of_order, query, cutoff):
    result = query.get("Vega", PY, as_of_valid_time="2025-04-01", as_of_record_time=cutoff)
    assert (result.answer.value, result.answer.status) == ("3.12", "active")
    assert result.alternatives == []  # 3.10 is not also "active"


def test_out_of_order_replay_keeps_the_closed_window(vega_replayed_out_of_order, query):
    result = query.get("Vega", PY, as_of_valid_time="2025-01-15",
                       as_of_record_time="2025-04-01")
    assert (result.answer.value, result.answer.valid_to) == ("3.10", datetime(2025, 2, 1))


def test_out_of_order_replay_before_the_first_write_was_recorded(
        vega_replayed_out_of_order, query):
    # On 15 February only 3.12 had been recorded; 3.10 was recorded on 1 March.
    result = query.get("Vega", PY, as_of_valid_time="2025-04-01",
                       as_of_record_time="2025-02-15")
    assert result.answer.value == "3.12" and result.alternatives == []


def test_sources_are_limited_to_those_known_at_record_time(ingest, query):
    ingest("Server B uses Python 3.11.", "wiki", "2025-03-10")
    ingest("Server B runs Python 3.11.", "log", "2025-03-20")
    then = query.get("Server B", PY, as_of_record_time="2025-03-15").answer
    now = query.get("Server B", PY).answer
    assert [s.name for s in then.sources] == ["ops wiki"]
    assert len(now.sources) == 2
    assert then.stored_confidence < now.stored_confidence


# --- context, contradictions, refinement, staleness ------------------------------

@pytest.fixture()
def scoped(ingest):
    ingest("Orders DB runs Postgres 16 in staging.", "monitor", "2025-03-01")
    ingest("Orders DB runs Postgres 14 in production.", "monitor", "2025-03-01")


def test_scoped_query_returns_only_that_scope(scoped, query):
    staging = query.get("Orders DB", "uses_postgres_version", {"environment": "staging"})
    production = query.get("Orders DB", "uses_postgres_version", {"environment": "production"})
    assert (staging.answer.value, staging.alternatives) == ("16", [])
    assert (production.answer.value, production.alternatives) == ("14", [])


def test_unscoped_query_returns_every_scope(scoped, query):
    result = query.get("Orders DB", "uses_postgres_version")
    values = {result.answer.value} | {a.value for a in result.alternatives}
    assert values == {"14", "16"}
    assert result.open_conflicts == []  # different scopes are not a conflict


def test_contested_answer_carries_its_conflict(ingest, query):
    ingest("Alice's office is in Berlin.", "hr", "2025-02-01")
    ingest("Alice's office is in Munich.", "directory", "2025-02-01")
    result = query.get("Alice", "office_location")
    assert result.answer.status == "contested"
    assert result.answer.value == "Berlin"  # tie: the incumbent is listed first
    assert [a.value for a in result.alternatives] == ["Munich"]
    assert len(result.open_conflicts) == 1
    note = result.open_conflicts[0]
    assert note.claim_id == result.answer.claim_id
    assert (note.other_value, note.other_sources) == ("Munich", ["office directory"])
    assert "unresolved conflict" in result.text and "Munich" in result.text


def test_resolved_conflict_is_no_longer_reported(ingest, query, pipeline):
    ingest("Alice's office is in Berlin.", "hr", "2025-02-01")
    ingest("Alice's office is in Munich.", "directory", "2025-02-01")
    conflict_id = query.get("Alice", "office_location").open_conflicts[0].conflict_id
    pipeline.resolve_conflict(conflict_id, "keep_b")
    result = query.get("Alice", "office_location")
    assert (result.answer.value, result.answer.status) == ("Munich", "active")
    assert result.open_conflicts == [] and result.alternatives == []


def test_refinement_is_the_answer_and_hides_the_broader_claim(ingest, query):
    ingest("Bob works in Engineering.", "hr", "2025-03-15")
    ingest("Bob works on the Platform team in Engineering.", "hr", "2025-05-20")
    result = query.get("Bob", "works_in")
    assert result.answer.value == "Engineering/Platform"
    assert result.alternatives == []
    # Before the refinement was true, the broader claim is the answer.
    assert query.get("Bob", "works_in", as_of_valid_time="2025-04-01").answer.value == "Engineering"


def test_rejected_claim_is_reported_but_never_the_answer(canonical, ingest, query):
    ingest("I heard Server A runs Python 2.7 now.", "rumor", "2025-08-01")
    result = query.get("Server A", PY)
    assert result.answer.value == "3.12"
    assert len(result.rejected_challenges) == 1 and "2.7" in result.rejected_challenges[0]
    # A question about March is not told about a rumour dated August.
    assert query.get("Server A", PY, as_of_valid_time="2025-03-01").rejected_challenges == []


def test_stale_claim_is_returned_with_a_warning(ingest, query):
    ingest("Server A uses Python 3.10.", "wiki", "2025-01-15")
    ingest("Server A supports legacy-auth-lib (requires Python <= 3.11).", "wiki", "2025-02-01")
    assert not query.get("Server A", "supports_library").answer.is_stale
    ingest("Server A migrated to Python 3.12.", "log", "2025-06-01")
    result = query.get("Server A", "supports_library")
    assert result.answer.is_stale and "3.12" in result.answer.stale_reason
    assert "stale" in result.text
    # Bitemporal: on March 1 the system had no reason to doubt it.
    assert not query.get("Server A", "supports_library",
                         as_of_record_time="2025-03-01").answer.is_stale


# --- history, profile, search ----------------------------------------------------

def test_history_lists_every_claim_including_rejected(canonical, ingest, query):
    ingest("I heard Server A runs Python 2.7 now.", "rumor", "2025-08-01")
    history = query.history("Server A", PY)
    assert [(h.value, h.status) for h in history] == [
        ("3.10", "superseded"), ("3.12", "active"), ("2.7", "rejected")]
    assert history[2].rejection_reason


def test_profile_answers_every_predicate(canonical, ingest, query):
    ingest("Server A supports requests.", "wiki", "2025-02-01")
    profile = query.profile("Server A")
    assert {a.predicate for a in profile} == {PY, "supports_library"}
    assert query.profile("Nobody") == []


def test_search_fallback_finds_claims_without_a_named_entity(canonical, scoped, query):
    response = query.ask("anything about postgres?")
    assert response.parsed.subject is None
    assert response.answers and response.answers[0].predicate == "uses_postgres_version"


# --- ranking ---------------------------------------------------------------------

def test_context_match_values():
    staging = {"environment": "staging"}
    assert ranking.context_match({}, {}) == 1.0
    assert ranking.context_match(staging, {"environment": "Staging"}) == 1.0
    assert ranking.context_match({}, staging) == ranking.SCOPED_FOR_UNSCOPED_QUERY
    assert ranking.context_match(staging, {}) == ranking.GENERAL_FOR_SCOPED_QUERY
    assert ranking.context_match(staging, {"environment": "production"}) == 0.0
    assert ranking.context_match(staging, {"region": "eu"}) == ranking.GENERAL_FOR_SCOPED_QUERY


def test_recency_and_score():
    at = datetime(2025, 9, 1)
    assert ranking.recency(at, at) == 1.0
    assert ranking.recency(datetime(2024, 9, 1), at) == pytest.approx(0.75, abs=1e-3)
    assert ranking.recency(datetime(2000, 1, 1), at) == pytest.approx(0.5, abs=1e-3)
    assert ranking.score(1.0, 0.8, 0.9, 0.5) == pytest.approx(0.36)
    assert ranking.score(0.0, 0.8, 0.9, 0.5) == 0.0


def test_exact_scope_outranks_a_general_claim(ingest, query):
    ingest("Orders DB runs Postgres 15.", "monitor", "2025-03-01")
    ingest("Orders DB runs Postgres 16 in staging.", "monitor", "2025-03-01")
    result = query.get("Orders DB", "uses_postgres_version", {"environment": "staging"})
    assert result.answer.value == "16"
    assert [a.value for a in result.alternatives] == ["15"]
    assert result.answer.score > result.alternatives[0].score


# --- natural-language parser -------------------------------------------------------

def test_find_subject_prefers_longest_match_and_aliases():
    assert find_subject("what runs on srv-a?", NAMES) == "Server A"
    assert find_subject("Where is Alice's office?", NAMES) == "Alice"
    assert find_subject("Tell me about the weather", NAMES) is None


def test_find_subject_handles_non_ascii_names():
    names = {"東京オフィス": [], "Jürgen": [], "Jurgen Smith": []}
    assert find_subject("Which Python version does 東京オフィス use?", names) == "東京オフィス"
    assert find_subject("Where is Jürgen's office?", names) == "Jürgen"


@pytest.mark.parametrize("question, predicate", [
    ("What Python version does Server A use?", "uses_python_version"),
    ("Which Postgres version does Orders DB run?", "uses_postgres_version"),
    ("Where is Alice's office?", "office_location"),
    ("Which team does Bob work in?", "works_in"),
    ("Does Server A support legacy-auth-lib?", "supports_library"),
    ("What is the meaning of life?", None),
])
def test_find_predicate(question, predicate):
    assert find_predicate(question) == predicate


def test_parse_valid_time_question():
    parsed = parse_question("What Python version did Server A use as of March 2025?",
                            NAMES, REFERENCE)
    assert (parsed.subject, parsed.predicate, parsed.mode) == ("Server A", PY, "current")
    assert parsed.as_of_valid_time == datetime(2025, 3, 1)
    assert parsed.as_of_record_time is None


def test_parse_belief_question_sets_record_time_to_end_of_day():
    parsed = parse_question(
        "What did the system believe on May 1 about Server A's Python version?",
        NAMES, REFERENCE)
    assert parsed.as_of_valid_time is None
    assert parsed.as_of_record_time == datetime(2025, 5, 1, 23, 59, 59)


def test_parse_scope_and_history():
    scoped = parse_question("Which Postgres version does Orders DB run in prod?",
                            NAMES, REFERENCE)
    assert scoped.context == {"environment": "production"}
    history = parse_question("Show the history of Server A's Python version", NAMES, REFERENCE)
    assert history.mode == "history" and history.as_of_valid_time is None


def test_ask_end_to_end(canonical, query):
    now = query.ask("What Python version does Server A use?")
    assert now.answers[0].answer.value == "3.12"
    march = query.ask("What Python version did Server A use as of March 2025?")
    assert march.answers[0].answer.value == "3.10"
    believed = query.ask("What did the system believe on May 1 about Server A's Python version?")
    assert believed.answers[0].answer.value == "3.10"
    assert believed.answers[0].answer.status == "active"
    history = query.ask("Show the history of Server A's Python version")
    assert [h.value for h in history.history] == ["3.10", "3.12"] and history.answers == []


# --- constraints and abstention (v2, item 4) ------------------------------------------

@pytest.fixture()
def people(ingest):
    ingest("Rita lives in Delhi.", "hr", "2025-01-01")
    ingest("Rita prefers Python for data work.", "wiki", "2025-01-01")
    ingest("Rita prefers Go for backend services.", "wiki", "2025-02-01")


def test_question_without_a_subject_keeps_its_date(canonical, query):
    response = query.ask("Which Python version was in use as of March 2025?")
    assert response.parsed.subject is None and response.question_type == "historical"
    assert [a.answer.value for a in response.answers] == ["3.10"]


def test_question_without_a_subject_keeps_its_scope(canonical, scoped, query):
    response = query.ask("Which Postgres version runs in staging?")
    assert response.question_type == "context"
    assert [(a.subject, a.answer.value) for a in response.answers] == [("Orders DB", "16")]
    assert response.answers[0].alternatives == []  # production is not mixed in


def test_preference_question_keeps_its_use(people, query):
    backend = query.ask("What does Rita prefer for backend work?")
    assert backend.parsed.context == {"use": "backend"}
    assert backend.answers[0].answer.value == "Go"
    assert backend.answers[0].alternatives == []
    frontend = query.ask("What does Rita prefer for frontend?")
    assert frontend.abstained is True and "use" in frontend.abstain_reason


def test_profile_request_returns_the_profile(people, query):
    response = query.ask("Tell me about Rita.")
    assert response.question_type == "profile" and response.abstained is False
    assert {a.predicate for a in response.answers} == {"lives_in", "prefers"}


@pytest.mark.parametrize("question", [
    "What is Server A's blood type?",        # a known subject, an attribute never stored
    "Which database does Server A use?",
    "Who won the World Cup?",                # nothing to do with memory
    "What is the capital of France?",
])
def test_abstains_when_nothing_relevant_is_stored(canonical, people, query, question):
    response = query.ask(question)
    assert response.abstained is True and response.answers == []
    assert "below the floor" in response.abstain_reason


def test_abstains_on_a_known_predicate_with_no_claim(canonical, query):
    response = query.ask("What Node version does Server A run?")
    assert response.abstained is True
    assert response.abstain_reason.startswith("No memory of Server A uses_node_version")


def test_a_favourite_question_abstains_on_the_preference_path(canonical, query):
    # Decision 50: "favourite <thing>" is a preference with use <thing>. Before, this
    # question went to the word search and abstained below the floor.
    response = query.ask("What is Server A's favourite opera?")
    assert response.abstained is True and response.question_type == "context"
    assert response.abstain_reason == "No memory of Server A prefers in scope {'use': 'opera'}."


def test_a_favourite_question_finds_the_preference_for_that_use(ingest, query):
    ingest("Rita prefers tea.", "hr", "2025-01-01")
    ingest("Rita's favourite backend framework is Rails.", "hr", "2025-02-01")
    ingest("My favourite shell is fish.", "hr", "2025-02-01")
    assert query.ask("What is Rita's favourite backend framework?").answers[0].answer.value \
        == "Rails"
    assert query.ask("What is my favourite shell?").answers[0].answer.value == "fish"


def test_search_by_words_still_finds_a_stored_value(canonical, people, query):
    response = query.ask("Anything about Delhi?")
    assert response.question_type == "search"
    assert response.answers[0].answer.value == "Delhi"


def test_relevance_floor_is_what_decides(people, session, clock):
    """A floor of 0 lets an unrelated question through; the tuned floor does not."""
    loose = QueryService(session, clock=clock, relevance_floor=0.0)
    assert loose.ask("Who won the World Cup?").answers != []
    tuned = QueryService(session, clock=clock)
    assert tuned.relevance_floor == ranking.RELEVANCE_FLOOR
    assert tuned.ask("Who won the World Cup?").abstained is True


def test_embedder_failure_abstains_instead_of_crashing(canonical, session, clock):
    class Broken:
        def embed(self, texts):
            raise TimeoutError("embedding service did not answer")

    response = QueryService(session, clock=clock, embedder=Broken()).ask("Anything about Delhi?")
    assert response.abstained is True
    assert response.abstain_reason.startswith("Search is unavailable (TimeoutError)")


# --- search cost (Decision 60) -----------------------------------------------------

class CountingEmbedder(HashingEmbedder):
    """Records every text it is asked to embed."""

    def __init__(self):
        super().__init__()
        self.embedded: list[str] = []

    def embed(self, texts):
        self.embedded.extend(texts)
        return super().embed(texts)


@pytest.fixture()
def sixty_servers(ingest):
    """More claims than the shortlist keeps (50): Server 1 to 60, each started later."""
    for i in range(1, 61):
        ingest(f"Server {i} runs Python 3.{i % 13}.", "wiki",
               f"2025-{1 + i // 10:02d}-{1 + i % 10:02d}")


def test_search_embeds_each_word_once_even_across_query_services(canonical, session, clock):
    embedder = CountingEmbedder()
    QueryService(session, clock=clock, embedder=embedder).ask("Anything about Delhi?")
    first = list(embedder.embedded)
    assert first and len(first) == len(set(first))
    # A new QueryService per request (as in the API) still reuses the embedder's words.
    QueryService(session, clock=clock, embedder=embedder).ask("Anything about Delhi?")
    assert embedder.embedded == first


def test_word_cache_starts_again_when_full(monkeypatch):
    monkeypatch.setattr(embeddings, "WORD_CACHE_LIMIT", 3)
    embedder = CountingEmbedder()
    embeddings.word_vectors(embedder, ["alpha", "beta"])
    vectors = embeddings.word_vectors(embedder, ["gamma", "delta"])  # 4 > 3: emptied first
    embeddings.word_vectors(embedder, ["alpha"])                      # so embedded again
    assert embedder.embedded == ["alpha", "beta", "gamma", "delta", "alpha"]
    assert vectors["gamma"] == HashingEmbedder().embed(["gamma"])[0]


def test_search_scores_only_the_shortlist(ingest, session, clock):
    for i in range(1, 61):  # each claim has one word of its own: box1 ... box60
        ingest(f"Box{i} runs Python 3.10.", "wiki", "2025-01-15")
    capped, full = CountingEmbedder(), CountingEmbedder()
    QueryService(session, clock=clock, embedder=capped).ask("lavender sunset")
    QueryService(session, clock=clock, embedder=full, search_candidates=1000).ask(
        "lavender sunset")
    assert sum(w.startswith("box") for w in set(capped.embedded)) == 50
    assert sum(w.startswith("box") for w in set(full.embedded)) == 60


@pytest.mark.parametrize("question", ["Which servers do we have?", "lavender sunset", "3"])
def test_shortlist_gives_the_same_answers_as_scoring_every_claim(
        sixty_servers, session, clock, question):
    capped = QueryService(session, clock=clock).ask(question)
    full = QueryService(session, clock=clock, search_candidates=1000).ask(question)
    assert capped.abstained == full.abstained
    assert [a.text for a in capped.answers] == [a.text for a in full.answers]


def test_many_equal_matches_still_rank_the_latest_first(sixty_servers, query):
    # Every claim matches "servers" equally; the shortlist's tie-break keeps the newest.
    response = query.ask("Which servers do we have?")
    assert [a.subject for a in response.answers] == ["Server 60", "Server 59", "Server 58"]


def test_shortlist_keeps_every_document_when_under_the_cap():
    assert ranking.shortlist(["zebra"], [frozenset({"tea"}), frozenset({"coffee"})], 2) == [0, 1]


def test_shortlist_keeps_the_documents_sharing_trigrams_in_their_order():
    documents = [frozenset({"tea"}), frozenset({"python", "version"}), frozenset({"coffee"}),
                 frozenset({"pythons"})]
    assert ranking.shortlist(["python"], documents, 2) == [1, 3]


def test_shortlist_ties_go_to_the_higher_prior_then_the_earlier_document():
    documents = [frozenset({"python"})] * 4
    assert ranking.shortlist(["python"], documents, 2, [0.1, 0.9, 0.5, 0.9]) == [1, 3]
    assert ranking.shortlist(["python"], documents, 2) == [0, 1]


def test_answer_carries_evidence_and_uncertainty(ingest, query):
    ingest("Maybe Rita lives in Pune.", "wiki", "2025-08-01")
    answer = query.ask("Where does Rita live?").answers[0]
    assert [(e.source, e.quote, e.hedged, e.extraction_method)
            for e in answer.answer.evidence] == [
        ("ops wiki", "Maybe Rita lives in Pune.", True, "rule")]
    assert any("hedged" in reason for reason in answer.uncertainty)
    assert any("below 0.70" in reason for reason in answer.uncertainty)


def test_contested_answer_lists_the_conflict_as_uncertainty(ingest, query):
    ingest("Alice's office is in Berlin.", "hr", "2025-08-01")
    ingest("Alice's office is in Munich.", "directory", "2025-08-01")
    answer = query.ask("Where is Alice's office?").answers[0]
    assert any(r.startswith("unresolved conflict with 'Munich'") for r in answer.uncertainty)


def test_firm_recent_answer_has_no_uncertainty(ingest, query):
    ingest("Server Z uses Python 3.12.", "log", "2025-08-25")
    ingest("Server Z uses Python 3.12.", "monitor", "2025-08-25")
    assert query.ask("What Python version does Server Z use?").answers[0].uncertainty == []


def test_parser_content_words_leave_out_question_words_subject_and_date():
    parsed = parse_question("What was Server A's favourite opera in March 2025?", NAMES,
                            REFERENCE)
    assert parsed.content_words == ["favourite", "opera"]
    assert parse_question("Tell me about Server A.", NAMES, REFERENCE).content_words == []


def test_first_person_question_is_about_the_user(ingest, query):
    assert query.ask("Where do I live?").abstained is True  # no "user" entity yet
    ingest("I live in Pune.", "wiki", "2025-01-01")
    ingest("Rita lives in Delhi.", "hr", "2025-01-01")
    response = query.ask("Where do I live?")
    assert response.parsed.subject == "user"
    assert [a.answer.value for a in response.answers] == ["Pune"]


# --- staleness at the time asked about (v2, item 5d) ---------------------------------

LIBRARY = "Server A supports legacy-auth-lib (requires Python <= 3.11)."


@pytest.fixture()
def broken_later(ingest):
    """The library's condition holds until Python 3.12 arrives on 2025-06-01."""
    ingest("Server A uses Python 3.10.", "wiki", "2025-01-15")
    ingest(LIBRARY, "wiki", "2025-02-01")
    ingest("Server A migrated to Python 3.12.", "log", "2025-06-01")


def test_an_earlier_time_gets_no_warning_from_a_later_change(broken_later, query):
    march = query.get("Server A", "supports_library", as_of_valid_time="2025-03-01")
    assert march.answer.is_stale is False and march.answer.stale_reason is None
    assert not [u for u in march.uncertainty if "stale" in u]
    [answer] = query.ask("Did Server A support legacy-auth-lib in March 2025?").answers
    assert answer.answer.value == "legacy-auth-lib" and answer.answer.is_stale is False


def test_a_time_after_the_change_still_warns_and_names_the_date(broken_later, query):
    july = query.get("Server A", "supports_library", as_of_valid_time="2025-07-01")
    assert july.answer.is_stale is True
    assert "but the value on 2025-07-01 is 3.12" in july.answer.stale_reason
    now = query.get("Server A", "supports_library")  # no time given: the stored flag
    assert now.answer.is_stale is True and "the current value is 3.12" in now.answer.stale_reason


@pytest.mark.parametrize("valid, known_by, stale", [
    ("2025-03-01", "2025-07-01", None),  # March, as known in July: 3.10 then (audit fix 8)
    ("2025-07-01", "2025-05-01", None),  # July, as known in May: the upgrade not yet known
    ("2025-07-01", "2025-08-01", "but the value on 2025-07-01 is 3.12"),
])
def test_staleness_with_a_record_cutoff_is_judged_at_the_time_asked_about(
        broken_later, query, valid, known_by, stale):
    answer = query.get("Server A", "supports_library", as_of_valid_time=valid,
                       as_of_record_time=known_by).answer
    assert answer.is_stale is (stale is not None)
    assert (answer.stale_reason is None) if stale is None else (stale in answer.stale_reason)


def test_a_condition_stated_after_the_cutoff_is_not_used(ingest, query):
    ingest("Server A uses Python 3.10.", "wiki", "2025-01-15")
    ingest("Server A supports legacy-auth-lib.", "wiki", "2025-02-01")
    ingest("Server A migrated to Python 3.12.", "log", "2025-06-01")
    ingest(LIBRARY, "wiki", "2025-02-01", recorded_at="2025-07-01")  # adds the condition
    def library(known_by):
        return query.get("Server A", "supports_library", as_of_valid_time="2025-07-01",
                         as_of_record_time=known_by).answer
    assert library("2025-06-15").is_stale is False
    assert library("2025-08-01").is_stale is True


def test_a_chain_uses_only_what_was_known_by_the_cutoff(ingest, query):
    ingest("Server A runs Postgres 14.", "wiki", "2025-01-01")
    ingest("Server A uses Python 3.10 (requires Postgres >= 14).", "wiki", "2025-01-15")
    ingest(LIBRARY, "wiki", "2025-02-01")
    # Learned in August: Postgres was downgraded back in March.
    ingest("Server A was downgraded to Postgres 13.", "log", "2025-03-01",
           recorded_at="2025-08-01")
    def library(known_by):
        return query.get("Server A", "supports_library", as_of_valid_time="2025-04-01",
                         as_of_record_time=known_by).answer
    assert library("2025-07-01").is_stale is False
    later = library("2025-08-15")
    assert later.is_stale is True and "which is itself stale" in later.stale_reason


def test_a_base_claim_rejected_at_the_cutoff_does_not_count(ingest, query):
    ingest("Server A uses Python 3.10.", "wiki", "2025-01-15")
    ingest(LIBRARY, "wiki", "2025-02-01")
    rumour = ingest("Server A runs Python 3.12.", "rumor", "2025-03-01")
    assert rumour.decision.action == "REJECT"
    answer = query.get("Server A", "supports_library", as_of_valid_time="2025-04-01",
                       as_of_record_time="2025-06-01").answer
    assert answer.is_stale is False


def test_a_base_value_recorded_after_the_cutoff_does_not_count(ingest, query):
    ingest(LIBRARY, "wiki", "2025-02-01")
    ingest("Server A uses Python 3.12.", "log", "2025-01-15", recorded_at="2025-03-01")
    def library(known_by):
        return query.get("Server A", "supports_library", as_of_valid_time="2025-02-15",
                         as_of_record_time=known_by).answer
    # On 20 February nothing was known about the Python version: unverified, not stale.
    assert library("2025-02-20").is_stale is False
    assert "3.12" in library("2025-03-15").stale_reason


def test_a_question_about_a_past_time_writes_nothing(broken_later, query, session):
    def counts():
        return (len(session.scalars(select(DecisionLog)).all()),
                len(session.scalars(select(ClaimRevision)).all()))

    before = counts()
    query.get("Server A", "supports_library", as_of_valid_time="2025-03-01")
    assert counts() == before
    library = session.scalars(select(Claim).where(Claim.predicate == "supports_library")).one()
    assert library.is_stale is True  # the stored flag (about now) is unchanged


def test_a_chain_of_conditions_is_checked_at_the_time_asked_about(ingest, query):
    ingest("Server A runs Postgres 14.", "wiki", "2025-01-01")
    ingest("Server A uses Python 3.10 (requires Postgres >= 14).", "wiki", "2025-01-15")
    ingest(LIBRARY, "wiki", "2025-02-01")
    ingest("Server A was downgraded to Postgres 13.", "log", "2025-06-01")
    now = query.get("Server A", "supports_library")
    assert now.answer.is_stale and "itself stale" in now.answer.stale_reason
    march = query.get("Server A", "supports_library", as_of_valid_time="2025-03-01")
    assert march.answer.is_stale is False
    july = query.get("Server A", "supports_library", as_of_valid_time="2025-07-01")
    assert july.answer.is_stale and "itself stale" in july.answer.stale_reason


# Audit fix 1: a named subject that is not in memory gets an abstention, not someone
# else's answer. Only a question with no subject looks at every subject.
@pytest.fixture()
def quartzbox(ingest):
    ingest("Quartzbox runs Python 3.13.", "wiki", "2025-01-01")
    ingest("Rita lives in Delhi.", "hr", "2025-01-01")


@pytest.mark.parametrize("question, name", [
    ("What Python version does Juniperbox run?", "Juniperbox"),
    ("Where does Juniperbox live?", "Juniperbox"),
    ("What is Juniperbox's office?", "Juniperbox"),
    ("Tell me about Juniperbox", "Juniperbox"),
    ("Show the history of Juniperbox", "Juniperbox"),
])
def test_a_named_subject_that_is_not_in_memory_abstains(quartzbox, query, question, name):
    response = query.ask(question)
    assert response.abstained is True and not any(a.found for a in response.answers)
    assert response.abstain_reason == f"I have no memory about {name}."


def test_the_same_question_about_a_known_subject_is_answered(quartzbox, query):
    [answer] = query.ask("What Python version does Quartzbox run?").answers
    assert (answer.subject, answer.answer.value) == ("Quartzbox", "3.13")


@pytest.mark.parametrize("question", [
    "Which Python versions are in use?", "Is Python 3.13 in use anywhere?"])
def test_a_question_with_no_subject_still_looks_at_every_subject(quartzbox, query, question):
    response = query.ask(question)
    assert [(a.subject, a.answer.value) for a in response.answers] == [("Quartzbox", "3.13")]


def test_a_stored_value_after_about_is_searched_not_treated_as_a_subject(quartzbox, query):
    response = query.ask("Tell me about Delhi")
    assert response.abstained is False
    assert [(a.subject, a.answer.value) for a in response.answers] == [("Rita", "Delhi")]


def test_a_first_person_question_abstains_when_memory_has_no_user(quartzbox, query):
    response = query.ask("Where do I live?")
    assert response.abstained is True and response.abstain_reason == "I have no memory about you."


# Audit fix 2: "history of X in 2024" lists only claims valid during 2024.
@pytest.fixture()
def two_versions(ingest):
    ingest("Quartzbox runs Python 3.11.", "wiki", "2024-03-01")
    ingest("Quartzbox runs Python 3.13.", "wiki", "2025-06-01")


@pytest.mark.parametrize("question, values", [
    ("Show the history of Quartzbox in 2024", ["3.11"]),
    ("Show the history of Quartzbox in 2025", ["3.11", "3.13"]),
    ("Show the history of Quartzbox", ["3.11", "3.13"]),
])
def test_history_with_a_year_lists_only_claims_valid_that_year(two_versions, query, question,
                                                               values):
    assert [entry.value for entry in query.ask(question).history] == values


def test_history_of_a_year_with_nothing_valid_abstains_and_says_the_period(two_versions, query):
    response = query.ask("Show the history of Quartzbox in 2023")
    assert response.history == [] and response.abstained is True
    assert response.abstain_reason == (
        "No recorded history of Quartzbox between 2023-01-01 and 2024-01-01.")


def test_a_window_ending_on_the_first_day_of_a_year_is_not_in_that_year(ingest, query):
    ingest("Quartzbox runs Python 3.11.", "wiki", "2024-03-01")
    ingest("Quartzbox runs Python 3.13.", "wiki", "2025-01-01")
    assert [e.value for e in query.ask("Show the history of Quartzbox in 2025").history] == [
        "3.13"]


# Audit fix 5: "Where is X based?" reads the slot that "X is based in" writes (ADR 0007).
@pytest.mark.parametrize("statement, question, predicate, value", [
    ("Rita is based in Delhi.", "Where is Rita based?", "lives_in", "Delhi"),
    ("I'm based in Goa.", "Where am I based?", "lives_in", "Goa"),
    ("Server K is based in Frankfurt.", "Where is Server K based?", "office_location",
     "Frankfurt"),
    ("The Atlas team is based in Berlin.", "Where is the Atlas team based?", "office_location",
     "Berlin"),
])
def test_based_in_round_trips_from_statement_to_question(ingest, query, statement, question,
                                                         predicate, value):
    written = ingest(statement, "hr", "2025-01-01").claim
    response = query.ask(question)
    assert written.predicate == response.parsed.predicate == predicate
    assert [a.answer.value for a in response.answers if a.found] == [value]


def test_an_explicit_office_question_about_a_person_still_reads_the_office(ingest, query):
    ingest("Kim has relocated to our Munich office.", "hr", "2025-01-01")
    response = query.ask("Where is Kim's office based?")
    assert response.parsed.predicate == "office_location"
    assert [a.answer.value for a in response.answers if a.found] == ["Munich"]
