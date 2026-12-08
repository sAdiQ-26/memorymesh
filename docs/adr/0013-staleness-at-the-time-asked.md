# ADR 0013: Staleness is judged at the time asked about

- **Status:** Accepted (v2 item 5d, commit `cea4101`; ARCHITECTURE Decision 52)
- **Where:** `memorymesh/engine/dependencies.py` (`problems_at`),
  `retrieval/query.py` (`get`)

## Context

A claim's stale flag describes the present. "Server A supports legacy-auth-lib (requires
Python <= 3.11)" is stale today because Server A moved to 3.12 in June. But asked "Did
Server A support legacy-auth-lib in March 2025?", the answer warned "the current value
is 3.12". In March the condition held.

## Decision

- When a question names a valid time, `get` re-checks each answer's conditions at that
  time with `DependencyManager.problems_at`, following chains of dependencies. The
  warning names the date: "but the value on 2025-07-01 is 3.12".
- If it also names a record time, the re-check uses only what was known then:
  conditions recorded by then, and each base claim as it was then (review fix 8,
  Decision 62). Before that fix, a cutoff kept the flag as recorded, so "the library in
  March, as known in July" was flagged by the June upgrade.
- This is **read-only**. The stored flag, its decision log and its revisions are
  unchanged. Stored state keeps the invariant "every state change is logged".
- A question with no time keeps the stored flag. A question with only a record time
  keeps the flag as it was recorded then (what the system believed).

## Consequences

- Past questions get past answers, without rewriting history.
- `history` still lists each claim with its current flags. Per-window stored staleness is
  future work.

## Alternatives considered

- **Store one stale flag per validity window:** correct but a schema change, and every
  write would need to recompute every window.
