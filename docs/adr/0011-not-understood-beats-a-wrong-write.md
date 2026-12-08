# ADR 0011: "Not understood" is better than a wrong write

- **Status:** Accepted (v2 item 3 follow-up, `283716a`; post-hoc fixes after held-out v2,
  `69dde6e`, `bb441c0`, `b962803`; ARCHITECTURE Decisions 42, 49, 50, 54)
- **Where:** `memorymesh/extraction/rule_based.py` (`_subject_problem`, `_value_problem`,
  `_place_problem`, `NOT_PRODUCTS`)

## Context

A regex extractor will misread some sentences. A misread that is stored is worse than a
miss:
- it can supersede a true fact;
- it is shown in answers with confidence;
- nobody is told.

Held-out v1 stored 6 false claims across 5 items. Examples:
- entities named "Back in 2019 I" and "Got an offer from TCS and" (with the value "them");
- "I have never lived in Chennai" stored as a positive `lives_in` claim.

In the decision benchmark, a team value "Platform team within Engineering" superseded a
correct claim.

## Decision

Before a clause is stored, three checks run. If any fails, the clause becomes "not
understood" with a reason. It is logged and can be retried (ADR 0004).
- **Subject check:** the words before the verb must be a name. A comma, pronoun, verb,
  conjunction or date phrase fails ("Back in 2019 I").
- **Value check:** the value must not be a pronoun, and a team must not still contain a
  unit word or "within".
- **Place check:** a home or office must be a place with a fitting owner (ADR 0007).

New patterns are written to fail closed:
- **Versions of any product** (Decision 49) need a capitalised name directly before a
  version number. Words for dates, places and units are excluded ("Floor 3",
  "March 2027", "Q3").
- A switch between two products is not read as a new version of the first.

## Consequences

- Held-out v2 stored 0 false claims and gave 0 wrong answers. Most of its 14 failures
  were reported as not understood: visible and retryable.
- The cost is recall. Held-out v2 is 9/30, and the main cause of failure is wording with
  no pattern.
- The checks are heuristics. Each has tests for what it must reject *and* for nearby
  sentences that must still work.

## Alternatives considered

- **Store with lower confidence instead of rejecting:** the false value would still
  appear in answers and take part in decisions.
