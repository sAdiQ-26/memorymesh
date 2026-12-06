"""M3: pure timeline arithmetic (no database)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from memorymesh.engine.temporal import Resume, plan_insertion


@dataclass
class Item:
    id: int
    valid_from: datetime
    valid_to: datetime | None = None


JAN, APR, MAY, JUN, AUG = (datetime(2025, m, 1) for m in (1, 4, 5, 6, 8))


def test_insert_into_empty_timeline():
    plan = plan_insertion([], JAN)
    assert plan.valid_to is None and plan.clip == [] and plan.is_latest
    assert plan.predecessor_id is None and plan.successor_id is None and plan.resume is None


def test_newer_value_clips_the_open_predecessor():
    plan = plan_insertion([Item(1, JAN)], JUN)
    assert plan.clip == [(1, JUN)]
    assert plan.predecessor_id == 1 and plan.successor_id is None
    assert plan.valid_to is None and plan.is_latest


def test_open_ended_insert_in_the_past_ends_at_the_next_claim():
    timeline = [Item(1, JAN, JUN), Item(2, JUN)]
    plan = plan_insertion(timeline, APR)
    assert plan.clip == [(1, APR)]
    assert plan.valid_to == JUN
    assert (plan.predecessor_id, plan.successor_id) == (1, 2)
    assert not plan.is_latest and plan.resume is None


def test_bounded_insert_splits_the_predecessor():
    timeline = [Item(1, JAN, JUN), Item(2, JUN)]
    plan = plan_insertion(timeline, APR, MAY)
    assert plan.clip == [(1, APR)] and plan.valid_to == MAY
    assert plan.resume == Resume(source_claim_id=1, valid_from=MAY, valid_to=JUN)
    assert not plan.is_latest


def test_bounded_insert_into_an_open_claim_resumes_it_open_ended():
    plan = plan_insertion([Item(1, JAN)], APR, MAY)
    assert plan.clip == [(1, APR)]
    assert plan.resume == Resume(source_claim_id=1, valid_from=MAY, valid_to=None)
    assert not plan.is_latest


def test_insert_before_everything_ends_at_the_first_claim():
    plan = plan_insertion([Item(1, APR)], JAN)
    assert plan.clip == [] and plan.valid_to == APR
    assert plan.predecessor_id is None and plan.successor_id == 1
    assert not plan.is_latest


def test_explicit_end_is_cut_back_to_the_next_claim():
    timeline = [Item(1, JAN, JUN), Item(2, JUN)]
    plan = plan_insertion(timeline, APR, AUG)
    assert plan.valid_to == JUN and plan.resume is None


def test_no_resume_when_the_predecessor_already_ended_inside_the_insert():
    plan = plan_insertion([Item(1, JAN, MAY)], APR, JUN)
    assert plan.clip == [(1, APR)] and plan.valid_to == JUN and plan.resume is None


def test_closed_adjacent_claim_is_the_predecessor_but_is_not_clipped():
    plan = plan_insertion([Item(1, JAN, APR)], APR)
    assert plan.clip == [] and plan.predecessor_id == 1 and plan.is_latest


def test_two_overlapping_claims_are_both_clipped_without_resume():
    # A contested pair: both open at the insert point.
    plan = plan_insertion([Item(1, JAN), Item(2, JAN)], APR, MAY)
    assert plan.clip == [(1, APR), (2, APR)] and plan.resume is None
