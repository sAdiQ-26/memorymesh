# ADR 0002: Bitemporal claims that are never deleted

- **Status:** Accepted (base version;
  [ARCHITECTURE.md invariants](../../ARCHITECTURE.md#invariants) 1, 2, 3, 8)
- **Where:** `memorymesh/core/models.py`, `engine/temporal.py`, `retrieval/query.py`

## Context

The problem statement asks three different questions:
- what is true now;
- what was true at a past time;
- what the system believed at a past time.

A store that overwrites old values can answer only the first.

## Decision

- Each claim has a **valid-time** window `[valid_from, valid_to)` (half-open, naive UTC)
  and a **record time** (`recorded_at`, `retracted_at`).
- A superseded claim is closed, not deleted. The only deletion in the codebase is
  `reset_db`, used for the demo workspace and tests.
- Every change to a claim's window, status, confidence or stale flag appends a
  `claim_revisions` row. A record-time query replays those rows to rebuild what was
  believed at that time.
- Every state change writes a `decision_log` row.

## Consequences

- "As of March" (valid time) and "known on May 1" (record time) give different, correct
  answers. The demo checks both.
- A late fact ("it briefly ran 3.11 in April") is inserted into the past timeline. The
  predecessor is split and resumed (3.10, 3.11, 3.10, 3.12).
- Storage grows with every change. Consolidating long chains without breaking
  record-time queries is listed as future work.

## Alternatives considered

- **Valid time only:** cannot say what the system believed before a late fact arrived.
- **Event sourcing with no claim table:** every query would need a replay. Revisions
  give the same history with a simple current view.
