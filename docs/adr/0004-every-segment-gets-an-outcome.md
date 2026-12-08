# ADR 0004: Every input segment gets an outcome

- **Status:** Accepted (v2 decision D2, item 2, commit `602055c`)
- **Where:** `memorymesh/engine/pipeline.py` (`ingest`, `retry_unparsed`),
  `core/schemas.py` (`Outcome`), `api/routes/memory.py`, `ui/app.js`

## Context

The first internal review found silent partial loss. In "Vega uses Python 3.12. Maya prefers …",
the first sentence was stored and the second left no trace. An UNPARSED row was written
only when the whole input produced nothing.

## Decision

- The input is split into sentences and clauses, keeping character spans.
- Each segment gets one outcome: accepted, corroborated, superseded, rejected, disputed,
  ended, nothing_to_close, ambiguous or unparsed.
- A segment that stores nothing gets its own `decision_log` row with the reason. No new
  table: decision D2 reuses the log.
- The response says whether extraction was complete, partial or failed.
- `POST /ingest/retry/{decision_id}` retries a failed segment, as it was or with edited
  text. The original row is kept, and the new row says which row it retries.

## Consequences

- Nothing the user said is silently dropped. A miss is visible and can be retried.
- "Not understood" becomes the safe failure mode for the extractor checks
  (ADR 0011).
- The ingest response is larger. The change is additive, so older clients still work.
