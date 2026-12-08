# ADR 0003: The demo runs in its own in-memory workspace

- **Status:** Accepted (v2 decision D1, item 1, commit `030aed5`; ARCHITECTURE Decision 33)
- **Where:** `memorymesh/api/workspace.py`, `api/deps.py`, `api/routes/demo.py`, `ui/app.js`

## Context

The first internal review found that `POST /demo/run` reset the application's only database, which
deleted real data. It also fixed the clock at 2025-09-01 for every client. Both were
reproduced before the fix.

## Decision

- The API holds two workspaces, each with its own engine, clock and write lock:
  - **real**: the configured database and the real clock;
  - **demo**: an in-memory SQLite database whose clock is fixed at the scenario's
    "today".
- A request uses the demo workspace only if it sends the header
  `X-MemoryMesh-Workspace: demo`. **No header always means real.** The demo is never the
  default.
- `/demo/run` and `/demo/reset` only ever touch the demo workspace, whatever header they
  get.
- The UI sends the header only after **Load demo scenario**, shows a badge ("Your data" or
  "Demo data (in memory)"), and has an **Exit demo** button.

## Consequences

- Loading or clearing the demo can no longer delete real data or change the real clock.
  `tests/test_demo_isolation.py` checks this.
- The demo data is lost when the server stops. That is acceptable for a demo.
- Writers are serialised per workspace, within one process.

## Alternatives considered

- **A second database file for the demo:** leaves files behind and adds configuration.
- **A query parameter instead of a header:** easier to leak into bookmarked URLs.
- **Keep one database but stop resetting it:** the demo would mix with real data.
