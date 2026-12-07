# ADR 0006: "Never" is logged, not applied

- **Status:** Accepted by the owner after review (v2 item 3 follow-up, commit `bf9e9e3`;
  ARCHITECTURE Decision 43). The owner considered the literal D4 behaviour and kept this.
- **Where:** `memorymesh/engine/rules.py` (`end_negated_claim`), `extraction/rule_based.py`

## Context

"Kiran has never worked at Infosys" is a negation, so ADR 0005 applies: it is never
stored as a fact. But it differs from "no longer". "No longer" says the fact held until
now. "Never" says it never held.

Suppose memory has "Kiran worked at Infosys from 2019" and END closes it at the "never"
statement's date. The timeline would then say Kiran worked there from 2019 until today,
which is exactly what the speaker denied.

## Decision

- A "never" statement is read as a negation with `never=True`. It never closes a claim.
- If a matching claim exists at any time, rule 1 logs `negation_not_applied` with the
  conflict and changes nothing.
- With no matching claim, it logs "nothing to close".

## Consequences

- The system never writes a timeline that asserts the denied fact.
- The disagreement is visible in the decision log, but it is not a CONTRADICT conflict
  and it does not lower the claim's confidence. A reviewer must read the log to see it.
- Held-out v2 item 20 ("never") passes: END `negation_nothing_to_close`, no positive
  claim stored.

## Alternatives considered

- **Literal D4 (close the claim at the statement's date):** asserts the opposite of what
  was said.
- **Retract the claim:** one "never" from any source would erase well-supported
  evidence. That would be too strong without a credibility check.
- **Open a CONTRADICT conflict:** the most informative option, but it needs a stored
  negative claim to be the other side (future work, see ADR 0005).
