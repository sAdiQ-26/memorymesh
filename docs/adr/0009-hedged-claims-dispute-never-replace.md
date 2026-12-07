# ADR 0009: A hedged statement can dispute a firm claim but never replace it

- **Status:** Accepted (v2 item 5c, folded into item 3; rule 9
  `contradict_hedged_challenge`)
- **Where:** `memorymesh/engine/rules.py`, `ClaimEvidence.hedged`

## Context

Before v2, hedging only lowered confidence (by a factor of 0.6). So "Maybe Rita has moved
to Bengaluru" at 0.48 superseded "Rita lives in Delhi" at 0.76. A rumour replaced a
fact. Whether it was rejected instead depended on landing just above or below the 0.5
reject ratio: a threshold edge, not a rule.

## Decision

- The extractor marks hedged statements ("maybe", "probably", "I think", "I heard",
  "possibly"). The flag is stored on each piece of evidence. A claim counts as hedged
  when every statement supporting it was hedged.
- Rule 9 fires when the statement is hedged, the predicate is single-valued, and a
  conflicting target that is not hedged has higher effective confidence. The result is
  CONTRADICT (both kept, marked disputed), never SUPERSEDE.
- The rule decides on the **flag**, not on a confidence threshold.

## Consequences

- A hedge is recorded as a dispute that a human or more evidence can settle. It does not
  silently become the truth.
- A hedged statement against an empty slot is still added, with lower confidence.
- A hedged statement against another hedged claim goes to the normal rules.
