# ADR 0005: A negation ends the claim it denies (END)

- **Status:** Accepted (v2 decision D4, item 3, commit `ced330b`; rule 1
  `end_negated_claim`)
- **Where:** `memorymesh/engine/rules.py`, `extraction/rule_based.py`

## Context

Before v2, "Server R no longer uses Python 3.9" was stored as an active claim that
Server R uses 3.9. That is the opposite of what was said.

## Decision

- A negated statement ("no longer", "doesn't … anymore", "left", "moved out of",
  "stopped") is never stored as a claim.
- Rule 1 runs first:
  - If a believed claim in the same slot has the denied value, it is closed at the
    statement's date (END), with a logged reason.
  - With nothing to close, it logs `negation_nothing_to_close`. Nothing is stored.
  - It logs `negation_not_applied` and changes nothing when the negation is hedged
    against a firm claim, too weak (`REJECT_RATIO`), about a timeless fact, or a "never"
    statement (ADR 0006).

## Consequences

- No negation can create a false positive fact.
- "Kiran left Flipkart" closes the employment at the statement's date.
- **Known limit:** a negation that arrives *before* the fact it denies has nothing to
  close. If the fact arrives later, it is believed. Order independence (invariant 10)
  holds for positive claims, not for negations. Fixing it needs stored negative claims,
  which are listed as future work.

## Alternatives considered

- **Store a negative claim:** the most complete option, but a larger change than the
  sprint allowed.
- **Ignore negations:** the old behaviour, which wrote false facts.
