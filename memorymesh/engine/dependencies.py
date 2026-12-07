"""Dependency propagation (truth-maintenance style).

A claim can rest on conditions over other slots, e.g. "Server A supports
legacy-auth-lib" rests on (Server A, uses_python_version) <= 3.11. When the
slot a condition refers to changes, the dependent claim is re-checked:

- condition broken, or the base claim is itself stale, or no current value
  can be found any more -> the dependent claim is flagged stale with a reason
- condition holds again -> the flag is cleared

A stale claim is never deleted or rejected; it is flagged for re-evaluation.
Flags propagate transitively to claims that depend on a flagged claim.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from memorymesh.core.models import (
    Action, Claim, ClaimStatus, DecisionLog, Dependency, EdgeType, Entity,
)
from memorymesh.core.predicates import REGISTRY, PredicateRegistry, normalize_operator, satisfies
from memorymesh.core.timeutil import contains, fmt
from memorymesh.engine.store import add_edge, believed_claims, snapshot


class DependencyManager:
    def __init__(self, session: Session, registry: PredicateRegistry = REGISTRY):
        self.session = session
        self.registry = registry

    def add(self, claim: Claim, on_entity_id: int, on_predicate: str, operator: str,
            value: str, at: datetime) -> Dependency:
        dependency = Dependency(
            claim_id=claim.id, on_entity_id=on_entity_id, on_predicate=on_predicate,
            operator=normalize_operator(operator), value=str(value), created_at=at,
        )
        self.session.add(dependency)
        self.session.flush()
        return dependency

    def dependencies_of(self, claim_id: int) -> list[Dependency]:
        return list(self.session.scalars(
            select(Dependency).where(Dependency.claim_id == claim_id).order_by(Dependency.id)))

    # -- evaluation ---------------------------------------------------------

    def _base_claims(self, dependency: Dependency, dependent: Claim, at: datetime) -> list[Claim]:
        """Current claims for the slot a dependency refers to.

        Prefers the dependent claim's own context, then unscoped claims, then
        any context. A claim that has been refined is skipped in favour of its
        refinement.
        """
        current = [
            c for c in believed_claims(self.session, dependency.on_entity_id,
                                       dependency.on_predicate)
            if contains(c.valid_from, c.valid_to, at)
        ]
        specific = [c for c in current if c.status != ClaimStatus.REFINED.value]
        current = specific or current
        for key in (dependent.context_key, ""):
            scoped = [c for c in current if c.context_key == key]
            if scoped:
                return scoped
        return current

    def _check(self, dependency: Dependency, dependent: Claim, at: datetime,
               on: str | None = None, base_stale=None):
        """Return (problem or None, base claims consulted).

        `on` names the date checked when it is not now ("the value on 2025-03-01");
        `base_stale(claim)` says whether a base claim is stale (default: its flag)."""
        value = f"the value on {on}" if on else "the current value"
        spec = self.registry.get(dependency.on_predicate)
        entity = self.session.get(Entity, dependency.on_entity_id)
        label = f"{entity.canonical_name} {dependency.on_predicate}"
        need = f"{dependency.operator} {dependency.value}"
        base = self._base_claims(dependency, dependent, at)
        if not base:
            ever_known = self.session.scalars(
                select(Claim.id).where(
                    Claim.subject_entity_id == dependency.on_entity_id,
                    Claim.predicate == dependency.on_predicate,
                )
            ).first()
            if ever_known is None:
                return None, []  # nothing known yet: unverified, but not contradicted
            missing = f"no value on {on}" if on else "no current value"
            return f"cannot be verified: {missing} for {label} (needs {need})", []
        for claim in base:
            try:
                holds = satisfies(spec.value_type, claim.object_value,
                                  dependency.operator, dependency.value)
            except ValueError as error:
                return f"cannot evaluate condition on {label}: {error}", base
            if not holds:
                return (f"requires {label} {need}, but {value} is "
                        f"{claim.object_value} (claim #{claim.id})"), base
        for claim in base:
            if base_stale(claim) if base_stale else claim.is_stale:
                return f"depends on claim #{claim.id}, which is itself stale", base
        return None, base

    def problems_at(self, claim: Claim, at: datetime,
                    _seen: frozenset[int] = frozenset()) -> str | None:
        """Why `claim`'s conditions fail at valid time `at`, or None. Reads only.

        Retrieval uses this for a question about a given time: the stored stale flag is
        about the present, so a later change must not warn about an earlier time
        (Decision 52).
        """
        seen = _seen | {claim.id}
        problems = []
        for dependency in self.dependencies_of(claim.id):
            problem, _ = self._check(
                dependency, claim, at, on=fmt(at),
                base_stale=lambda base: base.id not in seen
                and self.problems_at(base, at, seen) is not None)
            if problem:
                problems.append(problem)
        return "; ".join(problems) or None

    def evaluate_claim(
        self, claim: Claim, at: datetime, recorded_at: datetime, _seen: set[int] | None = None
    ) -> list[DecisionLog]:
        """Re-check one claim's dependencies. Returns the log rows written (may be empty)."""
        seen = _seen if _seen is not None else set()
        seen.add(claim.id)
        if claim.status in (ClaimStatus.REJECTED.value, ClaimStatus.RETRACTED.value):
            return []
        dependencies = self.dependencies_of(claim.id)
        if not dependencies:
            return []

        problems: list[str] = []
        for dependency in dependencies:
            problem, base = self._check(dependency, claim, at)
            for base_claim in base:
                add_edge(self.session, EdgeType.DEPENDS_ON, "claim", claim.id,
                         "claim", base_claim.id, None, recorded_at)
            if problem:
                problems.append(problem)

        stale, reason = bool(problems), ("; ".join(problems) or None)
        if stale == claim.is_stale and reason == claim.stale_reason:
            return []

        claim.is_stale, claim.stale_reason = stale, reason
        log = DecisionLog(
            action=(Action.MARK_STALE if stale else Action.CLEAR_STALE).value,
            rule="dependency_violated" if stale else "dependency_restored",
            reason=(f"claim #{claim.id} ('{claim.raw_text}') needs re-evaluation: {reason}"
                    if stale else
                    f"claim #{claim.id} ('{claim.raw_text}'): its dependencies hold again"),
            new_claim_id=None, affected_claim_ids=[claim.id],
            confidence_before={str(claim.id): claim.confidence},
            confidence_after={str(claim.id): claim.confidence},
            recorded_at=recorded_at,
        )
        self.session.add(log)
        self.session.flush()
        snapshot(self.session, claim, log, recorded_at)
        # Anything resting on this claim's own slot may now need flagging too.
        return [log] + self.reevaluate_slot(
            claim.subject_entity_id, claim.predicate, at, recorded_at, seen)

    def recheck_all(self, at: datetime, recorded_at: datetime) -> list[DecisionLog]:
        """Re-check every claim that has a dependency, against the values valid at `at`.

        Catches changes that were recorded earlier but take effect later (an upgrade
        announced for next month): once their date has arrived, dependents are
        flagged. Writes nothing when no flag changes.
        """
        claim_ids = self.session.scalars(
            select(Dependency.claim_id).distinct().order_by(Dependency.claim_id)).all()
        logs: list[DecisionLog] = []
        for claim_id in claim_ids:
            # A fresh `seen` per claim, so a base flagged later in this pass still
            # propagates to dependents checked earlier.
            logs.extend(self.evaluate_claim(self.session.get(Claim, claim_id), at, recorded_at))
        return logs

    def reevaluate_slot(
        self, entity_id: int, predicate: str, at: datetime, recorded_at: datetime,
        _seen: set[int] | None = None,
    ) -> list[DecisionLog]:
        """Re-check every claim that depends on (entity, predicate)."""
        seen = _seen if _seen is not None else set()
        dependent_ids = self.session.scalars(
            select(Dependency.claim_id).where(
                Dependency.on_entity_id == entity_id, Dependency.on_predicate == predicate,
            ).order_by(Dependency.claim_id)
        ).all()
        logs: list[DecisionLog] = []
        for claim_id in dict.fromkeys(dependent_ids):
            if claim_id in seen:
                continue
            logs.extend(self.evaluate_claim(self.session.get(Claim, claim_id), at,
                                            recorded_at, seen))
        return logs
