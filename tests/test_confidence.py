"""M4: confidence math."""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from memorymesh.core.predicates import REGISTRY
from memorymesh.engine import confidence as conf


def test_evidence_strength_and_noisy_or():
    assert conf.evidence_strength(0.8, 0.95) == pytest.approx(0.76)
    assert conf.evidence_strength(1.4, -1) == 0.0  # inputs are clamped to 0..1
    assert conf.noisy_or([]) == 0.0
    assert conf.noisy_or([0.76]) == pytest.approx(0.76)
    assert conf.noisy_or([0.76, 0.855]) == pytest.approx(1 - 0.24 * 0.145)
    assert conf.noisy_or([0.5, 0.5, 0.5]) == pytest.approx(0.875)


def test_contradiction_penalty_scales_with_opponent_strength():
    assert conf.contradiction_penalty(0.8, []) == 0.8
    assert conf.contradiction_penalty(0.8, [0.8]) == pytest.approx(0.8 * 0.6)
    assert conf.contradiction_penalty(0.8, [0.2]) == pytest.approx(0.8 * 0.9)
    assert conf.contradiction_penalty(0.8, [0.8, 0.8]) == pytest.approx(0.8 * 0.6 * 0.6)


def test_decay_factor_halves_every_half_life():
    assert conf.decay_factor(0, 365) == 1.0
    assert conf.decay_factor(365, 365) == pytest.approx(0.5)
    assert conf.decay_factor(730, 365) == pytest.approx(0.25)
    assert conf.decay_factor(1000, None) == 1.0   # no half-life: no decay
    assert conf.decay_factor(-10, 365) == 1.0     # not confirmed "in the future"


def test_initial_confidence_is_reliability_times_extraction(ingest):
    assert ingest("Server A uses Python 3.10.", "wiki", "2025-01-15").claim.confidence == (
        pytest.approx(0.8 * 0.95))
    hedged = ingest("I heard Server Q runs Python 3.8", "rumor", "2025-01-15").claim
    assert hedged.confidence == pytest.approx(0.2 * 0.6)


def test_three_independent_sources_raise_confidence(ingest):
    claim = ingest("Server B uses Python 3.11.", "wiki", "2025-03-10").claim
    assert claim.confidence == pytest.approx(0.76)
    ingest("Server B runs Python 3.11.", "log", "2025-03-11")
    assert claim.confidence == pytest.approx(1 - 0.24 * 0.145)
    ingest("server-b is on Py 3.11", "monitor", "2025-03-12")
    assert claim.confidence == pytest.approx(1 - 0.24 * 0.145 * 0.1925)
    assert conf.source_count(claim) == 3 and len(claim.evidence) == 3


def test_same_source_repeating_itself_is_not_corroboration(ingest):
    claim = ingest("Server B uses Python 3.11.", "wiki", "2025-03-10").claim
    result = ingest("Server B runs Python 3.11.", "wiki", "2025-03-20")
    assert result.decision.action == "CORROBORATE"
    assert len(claim.evidence) == 2 and conf.source_count(claim) == 1
    assert claim.confidence == pytest.approx(0.76)  # unchanged


def test_contradiction_lowers_both_sides(ingest):
    berlin = ingest("Alice's office is in Berlin.", "hr", "2025-02-01").claim
    munich = ingest("Alice's office is in Munich.", "directory", "2025-02-01").claim
    expected = 0.8075 * (1 - 0.5 * 0.8075)
    assert berlin.confidence == pytest.approx(expected)
    assert munich.confidence == pytest.approx(expected)


def test_corroborating_one_side_of_a_conflict_shifts_both(ingest):
    berlin = ingest("Alice's office is in Berlin.", "hr", "2025-02-01").claim
    munich = ingest("Alice's office is in Munich.", "directory", "2025-02-01").claim
    result = ingest("Alice works from the Berlin office", "wiki", "2025-02-01")
    assert result.decision.action == "CORROBORATE" and result.claim.id == berlin.id
    berlin_support = 1 - (1 - 0.8075) * (1 - 0.76)
    assert berlin.confidence == pytest.approx(berlin_support * (1 - 0.5 * 0.8075))
    assert munich.confidence == pytest.approx(0.8075 * (1 - 0.5 * berlin_support))
    assert berlin.confidence > munich.confidence
    assert (berlin.status, munich.status) == ("contested", "contested")  # still unresolved
    assert set(result.decision.confidence_after) == {str(berlin.id), str(munich.id)}


def test_decay_is_applied_when_reading_and_never_stored(ingest, session):
    claim = ingest("Server A migrated to Python 3.12.", "log", "2025-06-01").claim
    stored = claim.confidence
    confirmed = datetime(2025, 6, 1)
    at_once = conf.claim_effective_confidence(claim, REGISTRY, confirmed)
    one_half_life = conf.claim_effective_confidence(claim, REGISTRY, confirmed + timedelta(365))
    assert at_once == pytest.approx(stored)
    assert one_half_life == pytest.approx(stored / 2)
    session.refresh(claim)
    assert claim.confidence == pytest.approx(stored)


def test_decay_counts_from_the_last_confirmation(ingest):
    claim = ingest("Server A migrated to Python 3.12.", "log", "2025-06-01").claim
    at = datetime(2026, 6, 1)
    before = conf.claim_effective_confidence(claim, REGISTRY, at)
    ingest("server-a is running Py 3.12", "monitor", "2026-05-01")
    after = conf.claim_effective_confidence(claim, REGISTRY, at)
    assert conf.last_confirmed(claim) == datetime(2026, 5, 1)
    assert before == pytest.approx(0.855 * 0.5)
    assert after == pytest.approx(claim.confidence * 0.5 ** (31 / 365))
    assert after > 0.9


def test_closed_windows_and_timeless_predicates_do_not_decay(ingest):
    old = ingest("Server A uses Python 3.10.", "wiki", "2025-01-15").claim
    ingest("Server A migrated to Python 3.12.", "log", "2025-06-01")
    far_future = datetime(2030, 1, 1)
    assert old.valid_to is not None
    assert conf.claim_effective_confidence(old, REGISTRY, far_future) == pytest.approx(0.76)
    born = ingest("Dana was born in Lisbon.", "hr", "2025-01-01").claim
    assert conf.claim_effective_confidence(born, REGISTRY, far_future) == pytest.approx(0.8075)
