"""The conflict rules, in the order they are tried. First match wins.

Each rule is a pure function RuleContext -> Decision | None. To change
behaviour, edit a rule or reorder RULES; nothing else decides outcomes.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from memorymesh.core.models import Action
from memorymesh.core.predicates import ValueRelation
from memorymesh.core.timeutil import fmt
from memorymesh.engine.temporal import plan_insertion
from memorymesh.engine.types import Decision, RuleContext
from memorymesh.extraction.base import Verdict

# A weak statement cannot overturn an established claim.
REJECT_RATIO = 0.5              # "weak" = under half the existing claim's effective confidence
ESTABLISHED_CONFIDENCE = 0.7    # "established" = stored confidence at or above this
MIN_CREDIBLE_STRENGTH = 0.3     # below this a statement can add facts but never overturn one


def _describe(claims) -> str:
    return ", ".join(f"#{c.id} ({c.object_value})" for c in claims)


def reject_invalid_interval(ctx: RuleContext) -> Decision | None:
    c = ctx.candidate
    if c.valid_to is not None and c.valid_to <= c.valid_from:
        return Decision(
            Action.REJECT, "reject_invalid_interval",
            f"temporally impossible: window ends {fmt(c.valid_to)}, "
            f"on or before it starts {fmt(c.valid_from)}",
        )
    return None


def reject_predates_entity(ctx: RuleContext) -> Decision | None:
    c = ctx.candidate
    if ctx.entity_exists_from is not None and c.valid_from < ctx.entity_exists_from:
        return Decision(
            Action.REJECT, "reject_predates_entity",
            f"temporally impossible: dated {fmt(c.valid_from)}, but {c.subject_name} "
            f"has only existed since {fmt(ctx.entity_exists_from)}",
        )
    return None


def corroborate_same_value(ctx: RuleContext) -> Decision | None:
    same = [t for t in ctx.targets if ctx.relation(t) == ValueRelation.SAME]
    if not same:
        return None
    target = max(same, key=lambda t: (t.valid_from, t.id))
    return Decision(
        Action.CORROBORATE, "corroborate_same_value",
        f"same value as claim #{target.id}; recorded as extra evidence from "
        f"'{ctx.candidate.source_name}' instead of a new claim",
        [target.id],
    )


def corroborate_less_specific(ctx: RuleContext) -> Decision | None:
    covering = [t for t in ctx.targets if ctx.relation(t) == ValueRelation.OLD_MORE_SPECIFIC]
    if not covering:
        return None
    target = max(covering, key=lambda t: (len(t.object_value), t.id))
    return Decision(
        Action.CORROBORATE, "corroborate_less_specific",
        f"'{ctx.candidate.value}' is a less specific restatement of claim #{target.id} "
        f"('{target.object_value}'); recorded as supporting evidence",
        [target.id],
    )


def refine_more_specific(ctx: RuleContext) -> Decision | None:
    refinable = [t for t in ctx.targets if ctx.relation(t) == ValueRelation.NEW_MORE_SPECIFIC]
    if not refinable or ctx.conflicting_targets:
        return None
    target = max(refinable, key=lambda t: (len(t.object_value), t.id))
    return Decision(
        Action.REFINE, "refine_more_specific",
        f"'{ctx.candidate.value}' is more specific than and compatible with claim "
        f"#{target.id} ('{target.object_value}'); both kept, the new one is the current answer",
        [target.id],
    )


def coexist_multi_valued(ctx: RuleContext) -> Decision | None:
    if ctx.spec.single_valued or not ctx.targets:
        return None
    return Decision(
        Action.COEXIST, "coexist_multi_valued",
        f"'{ctx.spec.name}' can hold several values at once; kept alongside "
        f"{_describe(ctx.targets)}",
        [t.id for t in ctx.targets],
    )


def reject_low_credibility(ctx: RuleContext) -> Decision | None:
    if not ctx.spec.single_valued or not ctx.conflicting_targets:
        return None
    c = ctx.candidate
    strongest = max(ctx.conflicting_targets,
                    key=lambda t: (ctx.effective_confidence(t, c.valid_from), t.id))
    effective = ctx.effective_confidence(strongest, c.valid_from)
    ids = [t.id for t in ctx.conflicting_targets]
    strength = c.credibility
    described = f"strength {strength:.2f}"
    if c.pooled_claim_ids:
        described += (f", pooled with earlier claim(s) not believed alone: "
                      f"{', '.join(f'#{i}' for i in c.pooled_claim_ids)}")
    if strongest.confidence >= ESTABLISHED_CONFIDENCE and strength < REJECT_RATIO * effective:
        return Decision(
            Action.REJECT, "reject_low_credibility",
            f"source '{c.source_name}' ({described}) contradicts established "
            f"claim #{strongest.id} ('{strongest.object_value}', effective confidence "
            f"{effective:.2f}); under {REJECT_RATIO:.0%} of it, so not believed",
            ids,
        )
    if strength < MIN_CREDIBLE_STRENGTH and strength < effective:
        return Decision(
            Action.REJECT, "reject_low_credibility",
            f"source '{c.source_name}' ({described}) is below the minimum "
            f"{MIN_CREDIBLE_STRENGTH:.2f} needed to overturn claim #{strongest.id} "
            f"('{strongest.object_value}')",
            ids,
        )
    return None


def contradict_same_period(ctx: RuleContext) -> Decision | None:
    if not ctx.spec.single_valued:
        return None
    c = ctx.candidate
    clashing = [
        t for t in ctx.conflicting_targets
        if not ctx.spec.time_varying or t.valid_from == c.valid_from
    ]
    if not clashing:
        return None
    ids = [t.id for t in clashing]
    if ctx.judge is not None:
        verdicts = [ctx.judge.judge(c.raw_text, t.raw_text) for t in clashing]
        if all(v == Verdict.COMPATIBLE for v in verdicts):
            return Decision(
                Action.COEXIST, "contradict_same_period",
                f"values differ from {_describe(clashing)} for the same period, but the "
                "conflict judge found the statements compatible; kept side by side",
                ids,
            )
    period = (f"the same start ({fmt(c.valid_from)})" if ctx.spec.time_varying
              else "a value that does not change over time")
    return Decision(
        Action.CONTRADICT, "contradict_same_period",
        f"'{c.value}' conflicts with {_describe(clashing)} for {period}, and neither side "
        "is clearly more credible; both marked contested",
        ids,
    )


def extend_same_value_backward(ctx: RuleContext) -> Decision | None:
    c = ctx.candidate
    if not (ctx.spec.single_valued and ctx.spec.time_varying) or c.valid_to is not None:
        return None
    later = sorted((s for s in ctx.slot if s.valid_from > c.valid_from),
                   key=lambda s: (s.valid_from, s.id))
    if not later or ctx.relation(later[0]) != ValueRelation.SAME:
        return None
    target = later[0]
    plan = plan_insertion(ctx.conflicting_slot, c.valid_from, target.valid_from)
    return Decision(
        Action.CORROBORATE, "extend_same_value_backward",
        f"same value as claim #{target.id}, observed earlier; its start moves back from "
        f"{fmt(target.valid_from)} to {fmt(c.valid_from)}",
        [target.id] + [claim_id for claim_id, _ in plan.clip],
        plan=plan, extend_claim_id=target.id,
    )


def supersede_or_retroactive(ctx: RuleContext) -> Decision | None:
    if not (ctx.spec.single_valued and ctx.spec.time_varying) or not ctx.conflicting_slot:
        return None
    c = ctx.candidate
    plan = plan_insertion(ctx.conflicting_slot, c.valid_from, c.valid_to)
    if not plan.clip and plan.successor_id is None:
        return None
    ids = [claim_id for claim_id, _ in plan.clip]
    if plan.successor_id is not None:
        ids.append(plan.successor_id)
    by_id = {s.id: s for s in ctx.slot}
    closed = _describe(by_id[i] for i, _ in plan.clip) or "nothing"
    if plan.is_latest:
        return Decision(
            Action.SUPERSEDE, "supersede_or_retroactive",
            f"newer value for single-valued '{ctx.spec.name}': closes {closed} at "
            f"{fmt(c.valid_from)}; '{c.value}' is now current",
            ids, plan=plan,
        )
    resume = (f"; claim #{plan.resume.source_claim_id} resumes from "
              f"{fmt(plan.resume.valid_from)}" if plan.resume else "")
    return Decision(
        Action.RETROACTIVE_INSERT, "supersede_or_retroactive",
        f"information about the past: '{c.value}' inserted for {fmt(c.valid_from)} to "
        f"{fmt(plan.valid_to)}; closes {closed} at {fmt(c.valid_from)}{resume}",
        ids, plan=plan,
    )


def coexist_different_context(ctx: RuleContext) -> Decision | None:
    if not ctx.other_contexts:
        return None
    scopes = ", ".join(
        f"#{o.id} ({o.object_value} in {o.context or 'no scope'})" for o in ctx.other_contexts)
    return Decision(
        Action.COEXIST, "coexist_different_context",
        f"applies to scope {ctx.candidate.context or 'no scope'}; kept alongside {scopes}",
        [o.id for o in ctx.other_contexts],
    )


def add_new(ctx: RuleContext) -> Decision | None:
    return Decision(Action.ADD, "add_new", "no existing memory to reconcile with; stored as new")


DOMINANCE_MARGIN = 0.15  # opt-in auto-resolution: support lead needed to settle a conflict


def resolve_dominant_evidence(support_a: float, support_b: float) -> str | None:
    """Opt-in policy for an open conflict: keep the side whose support clearly dominates.

    Pure function over the two sides' un-penalised support (noisy-OR of their
    independent sources). Returns "keep_a", "keep_b", or None to leave the
    conflict open. Not part of RULES: it settles an existing conflict rather
    than classifying a new statement, and it only runs when enabled.
    """
    if support_a - support_b >= DOMINANCE_MARGIN:
        return "keep_a"
    if support_b - support_a >= DOMINANCE_MARGIN:
        return "keep_b"
    return None


@dataclass(frozen=True)
class Rule:
    name: str
    summary: str
    fn: Callable[[RuleContext], Decision | None]


RULES: tuple[Rule, ...] = (
    Rule("reject_invalid_interval", "REJECT a window that ends before it starts",
         reject_invalid_interval),
    Rule("reject_predates_entity", "REJECT a claim dated before its subject existed",
         reject_predates_entity),
    Rule("corroborate_same_value", "CORROBORATE: same value adds evidence, not a new claim",
         corroborate_same_value),
    Rule("corroborate_less_specific", "CORROBORATE: a vaguer restatement supports the "
         "specific claim", corroborate_less_specific),
    Rule("refine_more_specific", "REFINE: a compatible, more specific value", refine_more_specific),
    Rule("coexist_multi_valued", "COEXIST: multi-valued predicates keep every value",
         coexist_multi_valued),
    Rule("reject_low_credibility", "REJECT a weak source contradicting an established claim",
         reject_low_credibility),
    Rule("contradict_same_period", "CONTRADICT: different values for the same period, no "
         "clear winner", contradict_same_period),
    Rule("extend_same_value_backward", "CORROBORATE and move a claim's start earlier",
         extend_same_value_backward),
    Rule("supersede_or_retroactive", "SUPERSEDE or RETROACTIVE_INSERT into the timeline",
         supersede_or_retroactive),
    Rule("coexist_different_context", "COEXIST: same attribute, different scope",
         coexist_different_context),
    Rule("add_new", "ADD: nothing to reconcile with", add_new),
)
