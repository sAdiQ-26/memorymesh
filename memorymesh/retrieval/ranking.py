"""Ranking: score = relevance x effective confidence x context match x recency."""

from __future__ import annotations

from datetime import datetime
from functools import lru_cache
from math import sqrt

EXACT_MATCH = 1.0
SCOPED_FOR_UNSCOPED_QUERY = 0.9   # query has no scope; the claim is about one scope
GENERAL_FOR_SCOPED_QUERY = 0.6    # query names a scope; the claim is general
RECENCY_HALF_LIFE_DAYS = 365
# A search by words returns nothing whose relevance (word coverage, see
# retrieval/query.py) is below this. Tuned on eval/questions_dev.yaml only: every floor
# from 0.30 to 1.00 scored best there, and the rule fixed before the sweep picks the
# midpoint of that band. See eval/README.md.
RELEVANCE_FLOOR = 0.65
# A search scores relevance for at most this many claims: the ones whose words share the
# most character trigrams with the question (shortlist below). Fewer claims than this are
# all scored. A cost cap, not tuned (Decision 60).
SEARCH_CANDIDATES = 50


def _clean(context: dict | None) -> dict[str, str]:
    return {str(k).strip().lower(): str(v).strip().lower() for k, v in (context or {}).items()}


def context_match(query_context: dict | None, claim_context: dict | None) -> float:
    """How well a claim's scope fits the scope asked about. 0 excludes the claim."""
    query, claim = _clean(query_context), _clean(claim_context)
    if not query:
        return EXACT_MATCH if not claim else SCOPED_FOR_UNSCOPED_QUERY
    if any(key in claim and claim[key] != value for key, value in query.items()):
        return 0.0  # the claim is explicitly about a different scope
    if all(claim.get(key) == value for key, value in query.items()):
        return EXACT_MATCH
    return GENERAL_FOR_SCOPED_QUERY


def recency(valid_from: datetime, at: datetime) -> float:
    """Between 0.5 and 1: claims that started holding closer to `at` rank higher."""
    age_days = max(0.0, (at - valid_from).total_seconds() / 86400)
    return 0.5 + 0.5 * 0.5 ** (age_days / RECENCY_HALF_LIFE_DAYS)


def score(relevance: float, effective_confidence: float, context: float, recent: float) -> float:
    return relevance * effective_confidence * context * recent


@lru_cache(maxsize=65536)
def trigrams(word: str) -> frozenset[str]:
    padded = f"^{word}$"
    return frozenset(padded[i:i + 3] for i in range(len(padded) - 2))


def shortlist(words: list[str], documents: list[frozenset[str]], cap: int,
              priors: list[float] | None = None) -> list[int]:
    """Indexes (in order) of the documents worth scoring for these question words.

    All of them when there are at most `cap`. Otherwise the `cap` documents with the best
    cheap score: for each question word, the best trigram overlap with a document word
    (shared trigrams / sqrt of the two counts), summed. Equal scores are common (claims
    with the same shape), so ties go to the higher prior (the caller passes the cheap
    terms of the final ranking), then to the earlier document.
    """
    if len(documents) <= cap:
        return list(range(len(documents)))
    seen: dict[tuple[str, str], float] = {}

    def overlap(question_word: str, word: str) -> float:
        key = (question_word, word)
        if key not in seen:
            a, b = trigrams(question_word), trigrams(word)
            seen[key] = len(a & b) / sqrt(len(a) * len(b))
        return seen[key]

    cheap = [sum(max((overlap(q, w) for w in doc), default=0.0) for q in words)
             for doc in documents]
    prior = priors or [0.0] * len(documents)
    best = sorted(range(len(documents)), key=lambda i: (-cheap[i], -prior[i], i))[:cap]
    return sorted(best)
