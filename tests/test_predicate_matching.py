"""Pins the predicate-name matching margins of the hashing embedder.

PredicateRegistry.canonical maps an unseen predicate name (from the LLM
extractor or the generic "X's attribute is value" pattern) onto a registered
one when the embedding similarity is at least 0.72 and the registered name's
distinctive words appear in the new name. These scores were measured on
6 December 2026. If one of these tests fails, the embedder or the registry
changed: re-measure and re-tune the threshold deliberately.
"""

from __future__ import annotations

import pytest

from memorymesh.core.predicates import REGISTRY, shares_distinctive_words
from memorymesh.retrieval.embeddings import HashingEmbedder

THRESHOLD = 0.72
embedder = HashingEmbedder()


def score(a: str, b: str) -> float:
    return embedder.similarity(a.replace("_", " "), b.replace("_", " "))


# (unseen name, registered name or alias it should map through, measured score)
NEAR_VARIANTS = [
    ("supports_libraries", "supports_library", 0.7410),
    ("use_python_versions", "uses_python_version", 0.7628),
    ("born", "born_in", 0.7906),
    ("uses_python", "uses_python_version", 0.8001),
    ("supported_library", "supports_library", 0.8003),
    ("speaks_languages", "speaks_language", 0.8652),
    ("uses_node_versions", "uses_node_version", 0.8652),
    ("python_version_used", "python_version", 0.8790),
    ("uses_postgres_versions", "uses_postgres_version", 0.8981),
    ("office_locations", "office_location", 0.9095),
]

# Different products whose raw score clears the threshold. Only the
# distinctive-word guard keeps them out of uses_node_version.
WRONG_ABOVE_THRESHOLD = [
    ("uses_scala_version", "uses_node_version", 0.7201),
    ("uses_ruby_version", "uses_node_version", 0.7222),
    ("uses_deno_version", "uses_node_version", 0.7222),
    ("runs_ruby_version", "runs_node_version", 0.7379),
    ("uses_php_version", "uses_node_version", 0.7432),
    ("uses_mongo_version", "uses_node_version", 0.7570),
    ("uses_go_version", "uses_node_version", 0.7660),
]


@pytest.mark.parametrize("name,option,expected", NEAR_VARIANTS)
def test_near_variant_scores_are_pinned(name, option, expected):
    assert score(name, option) == pytest.approx(expected, abs=0.001)


@pytest.mark.parametrize("name,option,expected", WRONG_ABOVE_THRESHOLD)
def test_wrong_product_scores_are_pinned(name, option, expected):
    assert score(name, option) == pytest.approx(expected, abs=0.001)


def test_margin_between_weakest_near_variant_and_threshold():
    weakest = min(expected for _, _, expected in NEAR_VARIANTS)
    assert weakest - THRESHOLD == pytest.approx(0.021, abs=0.001)


def test_lexical_scores_alone_cannot_separate_right_from_wrong():
    """Documents why the guard exists: a wrong product outscores a right variant."""
    best_wrong = max(expected for _, _, expected in WRONG_ABOVE_THRESHOLD)
    weakest_right = min(expected for _, _, expected in NEAR_VARIANTS)
    assert best_wrong > weakest_right


@pytest.mark.parametrize("name,option,_", NEAR_VARIANTS)
def test_near_variants_map_to_the_registered_predicate(name, option, _):
    expected = REGISTRY.canonical(option)
    assert REGISTRY.canonical(name, embedder) == expected


@pytest.mark.parametrize("name,_option,_score", WRONG_ABOVE_THRESHOLD)
def test_other_products_are_not_merged_into_node(name, _option, _score):
    assert REGISTRY.canonical(name, embedder) == name


def test_registered_products_stay_apart():
    assert score("uses_python_version", "uses_postgres_version") == pytest.approx(0.6528, abs=0.001)
    assert score("uses_python_version", "uses_node_version") == pytest.approx(0.7035, abs=0.001)


def test_unrelated_and_borderline_names_are_kept_as_given():
    assert REGISTRY.canonical("favourite_colour", embedder) == "favourite_colour"
    # 0.7071, just under the threshold: kept, not guessed.
    assert score("work_in", "works_in") == pytest.approx(0.7071, abs=0.001)
    assert REGISTRY.canonical("work_in", embedder) == "work_in"


def test_shares_distinctive_words():
    assert shares_distinctive_words("use_python_versions", "uses_python_version")
    assert shares_distinctive_words("supported_library", "supports_library")
    assert shares_distinctive_words("born", "born_in")
    assert not shares_distinctive_words("uses_ruby_version", "uses_node_version")
    assert not shares_distinctive_words("uses_deno_version", "uses_node_version")
    assert not shares_distinctive_words("office", "office_location")
