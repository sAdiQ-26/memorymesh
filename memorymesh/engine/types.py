"""Data passed between the ingestion pipeline and the rule engine."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from functools import cached_property
from typing import Callable

from memorymesh.core.models import Action, Claim
from memorymesh.core.predicates import PredicateSpec, ValueRelation, value_relation
from memorymesh.core.timeutil import contains
from memorymesh.engine.temporal import InsertionPlan
from memorymesh.extraction.base import ConflictJudge


@dataclass
class Candidate:
    """An incoming claim after entity, predicate and value normalisation."""

    subject_id: int
    subject_name: str
    predicate: str
    value: str
    context: dict
    context_key: str
    valid_from: datetime
    valid_to: datetime | None
    strength: float  # source reliability x extraction confidence
    source_name: str
    raw_text: str
    # Earlier weak statements of the same value that were rejected on their own
    # (or lost an automatic resolution), and the noisy-OR of their independent
    # sources together with this statement. Filled in by the pipeline.
    pooled_claim_ids: list[int] = field(default_factory=list)
    pooled_strength: float | None = None
    hedged: bool = False    # said with uncertainty ("maybe ...")
    negated: bool = False   # says the fact no longer holds; value "" means any value
    never: bool = False     # a negation saying the fact never held ("has never ...")
    source_ref: str | None = None  # the message this statement came from (provenance)

    @property
    def credibility(self) -> float:
        """Strength used to decide whether this statement may overturn a claim."""
        return self.strength if self.pooled_strength is None else self.pooled_strength


@dataclass
class RuleContext:
    """Everything a rule may look at. Rules read this and never touch the database."""

    candidate: Candidate
    spec: PredicateSpec
    slot: list[Claim]            # believed claims with the same subject, predicate and context
    other_contexts: list[Claim] = field(default_factory=list)  # same subject+predicate, other scope
    entity_exists_from: datetime | None = None
    effective_confidence: Callable[[Claim, datetime], float] = lambda claim, at: claim.confidence
    judge: ConflictJudge | None = None
    # True when every statement supporting the claim was hedged (see ClaimEvidence.hedged).
    is_hedged: Callable[[Claim], bool] = lambda claim: False

    def relation(self, claim: Claim) -> ValueRelation:
        return value_relation(self.spec.value_type, self.candidate.value, claim.object_value)

    @cached_property
    def targets(self) -> list[Claim]:
        """Existing claims the candidate must be reconciled with.

        For time-varying predicates: those whose window contains the
        candidate's start. For timeless predicates windows mean nothing, so
        every believed claim in the slot is a target.
        """
        if not self.spec.time_varying:
            return list(self.slot)
        at = self.candidate.valid_from
        return [c for c in self.slot if contains(c.valid_from, c.valid_to, at)]

    @cached_property
    def conflicting_targets(self) -> list[Claim]:
        return [c for c in self.targets if self.relation(c) == ValueRelation.DIFFERENT]

    @cached_property
    def conflicting_slot(self) -> list[Claim]:
        """The slot's timeline as far as the candidate is concerned: claims with another value."""
        return [c for c in self.slot if self.relation(c) == ValueRelation.DIFFERENT]


@dataclass
class Decision:
    action: Action
    rule: str
    reason: str
    target_ids: list[int] = field(default_factory=list)
    plan: InsertionPlan | None = None
    extend_claim_id: int | None = None  # CORROBORATE that also moves a claim's start earlier
