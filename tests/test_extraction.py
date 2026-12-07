"""M2: rule-based extraction, entity resolution, embeddings, LLM output parsing."""

from __future__ import annotations

from datetime import datetime

import pytest

from memorymesh.core.predicates import REGISTRY
from memorymesh.extraction import build_extractor, build_judge
from memorymesh.extraction.base import Verdict
from memorymesh.extraction.entities import EntityResolver, name_key
from memorymesh.extraction.llm import (
    AnthropicExtractor, LLMConflictJudge, OpenAIClient, OpenAIExtractor, parse_json_object,
)
from memorymesh.extraction.rule_based import RuleBasedExtractor
from memorymesh.retrieval.embeddings import HashingEmbedder, build_embedder

extractor = RuleBasedExtractor()


def one(text, reference_time=None):
    claims = extractor.extract(text, reference_time)
    assert len(claims) == 1, claims
    return claims[0]


# --- rule-based extraction --------------------------------------------------

@pytest.mark.parametrize("text, subject, value", [
    ("Server A uses Python 3.10.", "Server A", "3.10"),
    ("Server A migrated to Python 3.12.", "Server A", "3.12"),
    ("server-a is running Py 3.12", "server-a", "3.12"),
    ("server-b is on Py 3.11", "server-b", "3.11"),
    ("The billing service was upgraded to Python 3.13.1", "billing service", "3.13.1"),
])
def test_python_version_phrasings(text, subject, value):
    claim = one(text)
    assert (claim.subject, claim.predicate, claim.object_value) == (
        subject, "uses_python_version", value)
    assert claim.subject_type == "system"
    assert claim.extraction_confidence == 0.95
    assert claim.valid_from is None and claim.valid_to is None


def test_other_products_map_to_their_own_predicate():
    assert one("Orders DB runs PostgreSQL 16").predicate == "uses_postgres_version"
    assert one("The API gateway uses Node.js 22").predicate == "uses_node_version"


def test_context_scope_is_extracted_and_removed_from_the_sentence():
    claim = one("Orders DB runs Postgres 16 in staging.")
    assert claim.subject == "Orders DB" and claim.object_value == "16"
    assert claim.context == {"environment": "staging"}
    assert one("Orders DB runs Postgres 14 in prod").context == {"environment": "production"}
    assert one("Orders DB runs Postgres 15 in the EU region").context == {"region": "eu"}


def test_bounded_past_episode_gets_a_closed_window():
    claim = one("Server A briefly ran Python 3.11 in April 2025.")
    assert claim.object_value == "3.11"
    assert claim.valid_from == datetime(2025, 4, 1)
    assert claim.valid_to == datetime(2025, 5, 1)


def test_state_change_with_a_date_gets_an_open_window():
    claim = one("Server A migrated to Python 3.12 on 2025-06-01.")
    assert claim.valid_from == datetime(2025, 6, 1) and claim.valid_to is None
    leading = one("Since June 2025, Server A uses Python 3.12.")
    assert leading.valid_from == datetime(2025, 6, 1) and leading.valid_to is None


def test_date_without_year_uses_the_reference_time():
    claim = one("Server A briefly ran Python 3.11 in April", reference_time=datetime(2025, 7, 10))
    assert claim.valid_from == datetime(2025, 4, 1)


def test_hedged_statement_lowers_confidence():
    claim = one("I heard Server A runs Python 2.7 now.")
    assert (claim.subject, claim.object_value) == ("Server A", "2.7")
    assert claim.extraction_confidence == 0.6


def test_dependency_condition_is_extracted():
    claim = one("Server A supports legacy-auth-lib (requires Python <= 3.11).")
    assert (claim.predicate, claim.object_value) == ("supports_library", "legacy-auth-lib")
    [dependency] = claim.dependencies
    assert (dependency.predicate, dependency.operator, dependency.value) == (
        "uses_python_version", "<=", "3.11")
    assert dependency.entity is None  # same subject


@pytest.mark.parametrize("text, place", [
    ("Alice's office is in Berlin.", "Berlin"),
    # Until v2 this case was "Alice is based in Munich." -> office_location. Since v2
    # (decision D5) a person "based in" a place lives there; see the test below.
    ("Alice is based in the Munich office.", "Munich"),
    ("Alice works from the Munich office", "Munich"),
    ("Alice relocated to the Paris office in June 2025", "Paris"),
])
def test_office_location_phrasings(text, place):
    claim = one(text)
    assert (claim.subject, claim.predicate, claim.object_value) == (
        "Alice", "office_location", place)
    assert claim.subject_type == "person"


@pytest.mark.parametrize("text, subject, predicate, place", [
    ("Alice is based in Munich.", "Alice", "lives_in", "Munich"),
    ("Rita lives in Delhi.", "Rita", "lives_in", "Delhi"),
    ("Rita has moved to Bengaluru.", "Rita", "lives_in", "Bengaluru"),
    ("Rita shifted to Pune.", "Rita", "lives_in", "Pune"),
    ("Rita is staying in Goa.", "Rita", "lives_in", "Goa"),
    # "office" stays for organisations, teams and systems (D5).
    ("The Atlas team is based in Berlin.", "Atlas team", "office_location", "Berlin"),
    ("Server K is based in Frankfurt.", "Server K", "office_location", "Frankfurt"),
])
def test_based_in_means_lives_in_for_people_and_office_otherwise(text, subject, predicate,
                                                                 place):
    claim = one(text)
    assert (claim.subject, claim.predicate, claim.object_value) == (subject, predicate, place)


def test_department_and_team_build_an_org_path():
    assert one("Bob works in Engineering.").object_value == "Engineering"
    claim = one("Bob works on the Platform team in Engineering.")
    assert (claim.predicate, claim.object_value) == ("works_in", "Engineering/Platform")


def test_multi_valued_statement_yields_several_claims():
    claims = extractor.extract("Carol speaks English, German and Hindi.")
    assert [c.object_value for c in claims] == ["English", "German", "Hindi"]
    assert {c.predicate for c in claims} == {"speaks_language"}


@pytest.mark.parametrize("text, subject, value, use", [
    ("My favourite shell is fish.", "user", "fish", "shell"),
    ("Rita's favorite backend framework is Phoenix.", "Rita", "Phoenix", "backend"),
    ("Alice's favourite colour is blue.", "Alice", "blue", "colour"),
])
def test_a_favourite_is_a_preference_with_a_use(text, subject, value, use):
    claim = one(text)  # Decision 50
    assert (claim.subject, claim.predicate, claim.object_value) == (subject, "prefers", value)
    assert claim.context == {"use": use} and claim.extraction_confidence == 0.95


def test_generic_attribute_pattern_and_unparsed_text():
    # The example was "Alice's favourite colour is blue." until Decision 50 made a
    # favourite a preference; "car colour" still takes the generic path.
    claim = one("Alice's car colour is blue.")
    assert (claim.predicate, claim.object_value) == ("car_colour", "blue")
    assert claim.extraction_confidence == 0.8
    assert extractor.extract("What a lovely day it is today!") == []


def test_several_sentences_are_extracted_independently():
    claims = extractor.extract("Server A uses Python 3.10. Server B uses Python 3.11.")
    assert [(c.subject, c.object_value) for c in claims] == [
        ("Server A", "3.10"), ("Server B", "3.11")]


# --- entity resolution ------------------------------------------------------

def test_name_key_ignores_case_spacing_and_punctuation():
    assert name_key("Server A") == name_key("server-a") == name_key("The SERVER_A") == "servera"


def test_resolver_reuses_entities_across_surface_forms(session):
    resolver = EntityResolver(session)
    first = resolver.resolve("Server A", "system")
    assert resolver.resolve("server-a").id == first.id
    assert resolver.resolve("Server B").id != first.id
    assert first.canonical_name == "Server A" and first.type == "system"


@pytest.mark.parametrize("variant", [
    "server a", "Server-A", "the Server A", "The server_a", "SERVER  A", "Server A.", " Server A ",
])
def test_resolver_merges_obvious_variants(session, variant):
    resolver = EntityResolver(session)
    first = resolver.resolve("Server A", "system")
    assert resolver.resolve(variant).id == first.id
    # And the other direction: the variant first, then the canonical spelling.
    resolver_b = EntityResolver(session)
    other = resolver_b.resolve(f"{variant} prime")
    assert resolver_b.resolve("Server A prime").id == other.id


@pytest.mark.parametrize("a,b", [
    ("Server A", "Server B"), ("Server A", "Server AA"), ("Server A", "Server A2"),
    ("München", "Mnchen"), ("東京", "北京"), ("Zürich", "Zurich"), ("Server A", "A Server"),
])
def test_resolver_does_not_merge_different_names(session, a, b):
    resolver = EntityResolver(session)
    assert resolver.resolve(a).id != resolver.resolve(b).id


def test_non_ascii_names_are_reused_not_duplicated(session):
    resolver = EntityResolver(session)
    tokyo = resolver.resolve("東京")
    assert name_key("東京") == "東京"
    assert resolver.resolve("東京").id == tokyo.id
    assert resolver.resolve("MÜNCHEN").id == resolver.resolve("München").id


def test_resolver_matches_declared_aliases(session):
    resolver = EntityResolver(session)
    entity = resolver.upsert("Orders DB", type="system", aliases=["orders database", "orders-pg"],
                             exists_from="2024-06-01")
    assert resolver.find("Orders Database").id == entity.id
    assert resolver.find("orders_pg").id == entity.id
    assert resolver.find("Payments DB") is None
    assert entity.exists_from == datetime(2024, 6, 1)
    # Upserting again merges aliases without duplicates.
    resolver.upsert("orders db", aliases=["orders-pg", "odb"])
    assert entity.aliases == ["orders database", "orders-pg", "odb"]


# --- embeddings -------------------------------------------------------------

def test_hashing_embedder_is_deterministic_and_ranks_similar_text_higher():
    embedder = HashingEmbedder()
    assert embedder.embed(["python version"]) == embedder.embed(["python version"])
    assert embedder.similarity("uses python version", "uses python version") == pytest.approx(1.0)
    near = embedder.similarity("runs python version", "uses python version")
    far = embedder.similarity("runs python version", "office location")
    assert near > far
    index, _ = embedder.most_similar("python versions", ["office location", "python version"])
    assert index == 1


def test_registry_can_map_unseen_predicate_names_with_an_embedder():
    embedder = HashingEmbedder()
    assert REGISTRY.canonical("use_python_versions", embedder) == "uses_python_version"
    assert REGISTRY.canonical("favourite_colour", embedder) == "favourite_colour"


# --- optional LLM layer (parsing only; no network) ---------------------------

def test_factories_default_to_offline_components(monkeypatch):
    for var in ("MEMORYMESH_EXTRACTOR", "MEMORYMESH_JUDGE", "MEMORYMESH_EMBEDDINGS",
                "ANTHROPIC_API_KEY", "OPENAI_API_KEY", "MEMORYMESH_LLM_MODEL"):
        monkeypatch.delenv(var, raising=False)
    assert isinstance(build_extractor(), RuleBasedExtractor)
    assert build_judge() is None
    assert isinstance(build_embedder(), HashingEmbedder)
    # Asking for an LLM without a key or model still gives the offline extractor.
    monkeypatch.setenv("MEMORYMESH_EXTRACTOR", "anthropic")
    assert isinstance(build_extractor(), RuleBasedExtractor)


def test_parse_json_object_tolerates_fences_and_prose():
    assert parse_json_object('```json\n{"claims": []}\n```') == {"claims": []}
    assert parse_json_object('Here you go: {"verdict": "compatible"} hope it helps') == {
        "verdict": "compatible"}
    with pytest.raises(ValueError):
        parse_json_object("[1, 2]")


def test_anthropic_extractor_parses_a_model_response():
    calls = []

    def fake_post(url, headers, body):
        calls.append((url, headers, body))
        return {"content": [{"type": "text", "text": """{"claims": [{
            "subject": "Server A", "subject_type": "system",
            "predicate": "uses_python_version", "object": "3.12",
            "context": {"environment": "production"}, "valid_from": "2025-06-01",
            "valid_to": null, "confidence": 0.9,
            "dependencies": [{"predicate": "uses_python_version", "operator": "<=",
                              "value": "3.12"}]}]}"""}]}

    claims = AnthropicExtractor("key", "some-model", post=fake_post).extract(
        "Server A was moved onto Python 3.12 in production on 1 June 2025.")
    [claim] = claims
    assert (claim.subject, claim.predicate, claim.object_value) == (
        "Server A", "uses_python_version", "3.12")
    assert claim.context == {"environment": "production"}
    assert claim.valid_from == datetime(2025, 6, 1) and claim.extraction_confidence == 0.9
    assert claim.dependencies[0].operator == "<="
    url, headers, body = calls[0]
    assert url.endswith("/v1/messages") and headers["x-api-key"] == "key"
    assert body["model"] == "some-model"


def test_llm_extractor_falls_back_to_rules_on_failure_or_garbage():
    def broken_post(url, headers, body):
        raise RuntimeError("network down")

    claims = OpenAIExtractor("key", "some-model", post=broken_post).extract(
        "Server A uses Python 3.10.")
    assert [(c.subject, c.object_value) for c in claims] == [("Server A", "3.10")]

    def garbage_post(url, headers, body):
        return {"choices": [{"message": {"content": "not json at all"}}]}

    claims = OpenAIExtractor("key", "some-model", post=garbage_post).extract(
        "Server A uses Python 3.10.")
    assert [(c.subject, c.object_value) for c in claims] == [("Server A", "3.10")]


def test_llm_judge_returns_verdict_and_unsure_on_failure():
    def compatible(url, headers, body):
        return {"choices": [{"message": {"content": '{"verdict": "compatible"}'}}]}

    def broken(url, headers, body):
        raise RuntimeError("boom")

    assert LLMConflictJudge(OpenAIClient("k", "m", post=compatible)).judge("a", "b") == (
        Verdict.COMPATIBLE)
    assert LLMConflictJudge(OpenAIClient("k", "m", post=broken)).judge("a", "b") == Verdict.UNSURE


# --- v2: relative dates, extraction method labels --------------------------------

@pytest.mark.parametrize("phrase, start, end", [
    ("yesterday", datetime(2026, 11, 30), datetime(2026, 12, 1)),
    ("today", datetime(2026, 12, 1), datetime(2026, 12, 2)),
    ("three weeks ago", datetime(2026, 11, 10), datetime(2026, 11, 11)),
    ("last week", datetime(2026, 11, 24), datetime(2026, 11, 25)),
    ("last month", datetime(2026, 11, 1), datetime(2026, 12, 1)),
    ("two months ago", datetime(2026, 10, 1), datetime(2026, 11, 1)),
    ("last year", datetime(2025, 1, 1), datetime(2026, 1, 1)),
])
def test_relative_dates_resolve_against_the_statement_date(phrase, start, end):
    from memorymesh.core.timeutil import parse_relative_date

    span = parse_relative_date(phrase, datetime(2026, 12, 1, 15, 30))
    assert (span.start, span.end) == (start, end)


def test_relative_date_parser_returns_none_for_other_text():
    from memorymesh.core.timeutil import parse_relative_date

    assert parse_relative_date("soon", datetime(2026, 12, 1)) is None


def test_extraction_method_is_labelled_rule_llm_or_fallback():
    assert one("Server A uses Python 3.10.").method == "rule"

    def answer(url, headers, body):
        return {"choices": [{"message": {"content": """{"claims": [{
            "subject": "Server A", "predicate": "uses_python_version", "object": "3.12",
            "hedged": true, "negated": false}]}"""}}]}

    [claim] = OpenAIExtractor("key", "some-model", post=answer).extract(
        "Server A is probably on Python 3.12 now.")
    assert claim.method == "llm" and claim.hedged is True and claim.negated is False

    def broken(url, headers, body):
        raise RuntimeError("network down")

    [claim] = OpenAIExtractor("key", "some-model", post=broken).extract(
        "Server A uses Python 3.10.")
    assert claim.method == "fallback"



# --- first person, subject and value checks (v2, item 3 follow-up) ----------------------

@pytest.mark.parametrize("text, predicate, value", [
    ("I live in Pune.", "lives_in", "Pune"),
    ("I'm based in Goa.", "lives_in", "Goa"),
    ("I've moved to Mysuru.", "lives_in", "Mysuru"),
    ("I work at Zoho.", "works_at", "Zoho"),
    ("I am working for Infosys.", "works_at", "Infosys"),
    ("My office is in Kochi.", "office_location", "Kochi"),
    ("I prefer Go for scripting.", "prefers", "Go"),
    ("In 2020 I worked at Wipro.", "works_at", "Wipro"),
])
def test_first_person_is_the_user_entity(text, predicate, value):
    claim = one(text, datetime(2026, 12, 1))
    assert (claim.subject, claim.subject_type, claim.predicate, claim.object_value) == (
        "user", "person", predicate, value)


def test_first_person_agent_still_names_the_thing_changed():
    claim = one("I upgraded Server N to Postgres 17.")
    assert (claim.subject, claim.object_value) == ("Server N", "17")


@pytest.mark.parametrize("text, subject", [
    ("Server I runs Python 3.8.", "Server I"),           # a letter name, not a pronoun
    ("The user service runs Python 3.11.", "user service"),  # not first person
    ("IT team works from the Pune office.", "IT team"),  # "IT" is not "it"
])
def test_names_that_look_like_pronouns_are_kept(text, subject):
    assert one(text).subject == subject


@pytest.mark.parametrize("text", [
    "Back in 2020 I worked at Zoho.",          # a date phrase before the subject
    "I honestly like green tea.",              # a word between "I" and the verb
    "I'm Ravi, I work at Zoho.",               # two clauses read as one subject
    "Got a call from Zoho and joined them.",   # no subject at all
    "Asha, the new hire, moved to Pune.",     # a comma inside the subject
])
def test_words_before_the_verb_that_are_not_a_name_are_not_stored(text):
    [segment] = extractor.extract_segments(text)
    assert segment.claims == []
    assert segment.problem == "unparsed"
    assert "is not a name" in segment.detail


def test_a_pronoun_value_is_not_stored():
    [segment] = extractor.extract_segments("Zoya joined them.")
    assert segment.claims == [] and "does not say what it refers to" in segment.detail


def test_a_team_value_that_is_not_clean_is_not_stored():
    [segment] = extractor.extract_segments("Mia is now part of the Data team within Research.")
    assert segment.claims == [] and "could not be read cleanly" in segment.detail
    # The same fact in a shape the team pattern reads cleanly is still understood.
    claim = one("Mia works on the Data team in Research.")
    assert (claim.predicate, claim.object_value) == ("works_in", "Research/Data")


def test_a_clause_that_was_understood_is_kept_when_the_next_one_is_not():
    segments = extractor.extract_segments("Priya lives in Delhi and I honestly like tea.")
    assert [(c.subject, c.object_value) for c in segments[0].claims] == [("Priya", "Delhi")]
    assert segments[1].claims == [] and "is not a name" in segments[1].detail


@pytest.mark.parametrize("text, subject, predicate, value", [
    ("Kiran has never worked at Infosys.", "Kiran", "works_at", "Infosys"),
    ("Server A has never used Python 3.9.", "Server A", "uses_python_version", "3.9"),
    ("Server B never ran Node 16.", "Server B", "uses_node_version", "16"),
    ("I've never lived in Chennai.", "user", "lives_in", "Chennai"),
])
def test_never_is_a_negation_that_says_the_fact_never_held(text, subject, predicate, value):
    claim = one(text, datetime(2026, 12, 1))
    assert (claim.subject, claim.predicate, claim.object_value) == (subject, predicate, value)
    assert claim.negated is True and claim.never is True


def test_other_negations_are_not_never():
    claim = one("Kiran no longer works at Infosys.")
    assert claim.negated is True and claim.never is False


# Decision 54 (fixed post-hoc after held-out v2): a home or office must be a place, and
# belong to a person (home) or to a person, team, org or system (office).
@pytest.mark.parametrize("text, reason", [
    ("The launch moved to March 2027.", "does not look like a person"),
    ("The team moved to Sprint 14.", "names a unit or a stage ('Sprint')"),
    ("The meeting moved to Pune.", "does not look like a person"),
    ("The release is based in Mumbai.", "does not look like a person"),
    ("The launch moved to our Pune office.", "is not a person, team, organisation or system"),
    ("Asha moved to Sector 62.", "names a unit or a stage ('Sector')"),
    ("Payments team moved to Phase 2.", "names a unit or a stage ('Phase')"),
    ("Billing Service moved to Release 5.", "names a unit or a stage ('Release')"),
    ("Rita moved to Q3.", "is a date or a number"),
    ("Rita moved to 2027.", "is a date or a number"),
    ("Rita moved to Friday.", "is a date or a number"),
])
def test_a_date_a_unit_or_a_thing_is_not_stored_as_a_home_or_office(text, reason):
    [segment] = extractor.extract_segments(text)
    assert segment.claims == [] and segment.problem == "unparsed"
    assert reason in segment.detail


@pytest.mark.parametrize("text, subject, predicate, value", [
    ("Rita moved to Pune.", "Rita", "lives_in", "Pune"),
    ("The Platform team moved to Bangalore.", "Platform team", "office_location", "Bangalore"),
    ("I moved to Pune.", "user", "lives_in", "Pune"),
    ("Server A is based in Mumbai.", "Server A", "office_location", "Mumbai"),
    ("Kim has relocated to our Munich office.", "Kim", "office_location", "Munich"),
    ("Asha lives in MG Road.", "Asha", "lives_in", "MG Road"),
    ("Ravi moved to New York.", "Ravi", "lives_in", "New York"),
])
def test_real_homes_and_offices_next_to_those_are_still_read(text, subject, predicate, value):
    claim = one(text)
    assert (claim.subject, claim.predicate, claim.object_value) == (subject, predicate, value)


def test_a_date_after_the_place_is_still_the_start_of_the_home():
    claim = one("Rita moved to Mumbai in March 2027.")
    assert (claim.object_value, claim.valid_from) == ("Mumbai", datetime(2027, 3, 1))
