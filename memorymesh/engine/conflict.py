"""ConflictEngine: runs the ordered rules and returns one Decision."""

from __future__ import annotations

from memorymesh.engine.rules import RULES, Rule
from memorymesh.engine.types import Decision, RuleContext


class ConflictEngine:
    def __init__(self, rules: tuple[Rule, ...] = RULES):
        self.rules = rules

    def decide(self, ctx: RuleContext) -> Decision:
        """Return the decision of the first rule that applies.

        The last rule (add_new) always applies, so this always returns.
        """
        for rule in self.rules:
            decision = rule.fn(ctx)
            if decision is not None:
                return decision
        raise RuntimeError("rule list must end with a rule that always applies")

    def describe(self) -> list[dict]:
        return [{"order": i + 1, "name": r.name, "summary": r.summary}
                for i, r in enumerate(self.rules)]
