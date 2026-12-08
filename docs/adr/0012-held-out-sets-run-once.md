# ADR 0012: Held-out sets are run once, and later fixes are labelled post-hoc

- **Status:** Accepted (v2 decision D6 and the owner's evaluation rules)
- **Where:** `eval/heldout.py`, `eval/heldout_results.md`, `eval/heldout_v2_results.md`,
  `.gitignore`

## Context

The rule author also wrote the decision benchmark labels. So high benchmark scores show
that the documented behaviour is implemented, not that the system understands other
people's sentences. An independent measure was needed, and it would be worthless if
rules were tuned against it.

## Decision

- The project owner wrote each held-out set (30 items each). The item files are
  gitignored and were not read while rules were written.
- Each set is run **once**, with fixed conventions:
  - a fresh in-memory database and the rule-based extractor;
  - setup recorded on 2024-01-01 and the item on 2026-12-01;
  - questions go to `recall()`.
- Grading is by hand: PASS, PARTIAL, FAIL, or PASS (vacuous) when the label holds only
  because nothing was stored. The grades are committed with the raw trace.
- **v1: 7/30** (at `af1725e`). **v2: 9/30** (at `07f67fd`, run in a separate worktree).
  These are the official scores.
- Any fix written after reading a set is labelled "post-hoc" in its commit, its
  ARCHITECTURE decision and `eval/README.md`. Its dev cases use different names and
  sentences. The set is **not re-run** as an official number.

## Consequences

- The reported independent numbers are low, and they are real.
- 7 → 9 is not a controlled comparison, because the two sets contain different items.
- Post-hoc fixes (any-product versions, favourites, the place check) improve the system
  but have no independent score yet. A third held-out set, ideally written by someone
  else, is the next measurement.
