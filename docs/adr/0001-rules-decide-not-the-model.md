# ADR 0001: The rules decide, not a model

- **Status:** Accepted (base version;
  [ARCHITECTURE.md invariants](../../ARCHITECTURE.md#invariants) 5 and 9)
- **Where:** `memorymesh/engine/rules.py` (`RULES`), `engine/conflict.py`

## Context

Every new statement needs one decision against what is already believed: add it, support
an existing claim, replace one, insert it into the past, refine one, keep both, dispute
one, reject it, or close one (END). An LLM could make that call, but its answer can change
between runs. It also cannot be unit-tested rule by rule, and it gives no stable reason a
reviewer can check.

## Decision

The decision is made by an ordered list of 14 pure functions. Each reads a `RuleContext`
and returns a `Decision` or nothing. The first rule that fires wins. Its name and a
human-readable reason go into `decision_log`. All writes happen in the pipeline, never
in a rule.

An LLM may only:
- extract claims from text (`Extractor`), or
- break a tie on a same-period contradiction (`ConflictJudge`, rule 10).

Both sit behind interfaces, and the deterministic path is the default.

## Consequences

- The same input gives the same decisions, and the demo output is reproducible.
- Each rule has unit tests for when it fires and when it does not. The rule order is
  documented in ARCHITECTURE §3.
- A permutation test checks that the final timeline does not depend on arrival order
  (invariant 10).
- The cost: rules only see what the extractor gives them. Most of the remaining errors
  are extraction errors, not decision errors (see the held-out results).

## Alternatives considered

- **An LLM picks the action:** rejected because it is not reproducible or explainable.
- **One big scoring function:** rejected because a single score hides which condition
  decided.
