# HANDOFF

State of MemoryMesh at the end of the base build (5 December 2026), for whoever continues
it. Read `CLAUDE.md` first for how to run things and the invariants.

## What is done

All seven milestones of the base version are complete.

| Area | State |
|---|---|
| Data model | 9 tables: entities, sources, claims, claim_evidence, claim_revisions, edges, conflicts, dependencies, decision_log |
| Extraction | Rule-based extractor (no key). LLM extractor and conflict judge for Anthropic and OpenAI behind interfaces, selected by environment variables |
| Conflict engine | 12 ordered, named, pure rules covering ADD, CORROBORATE, SUPERSEDE, RETROACTIVE_INSERT, REFINE, COEXIST, CONTRADICT, REJECT |
| Temporal | Half-open validity windows, one insertion algorithm, bounded inserts split and resume the predecessor, result independent of arrival order |
| Confidence | Reliability × extraction confidence, noisy-OR across independent sources, contradiction penalty, read-time decay |
| Dependencies | Condition-based, transitive staleness, cleared when the condition holds again |
| Retrieval | Current truth, as-of valid time, as-of record time, history, profile, natural-language questions, ranking |
| API | 16 endpoints (FastAPI), including manual conflict resolution, graph export, audit log |
| UI | One static page: graph coloured by status, claim detail with provenance, decisions and revisions, ask, conflicts, decisions, add, demo |
| Demo | `python -m memorymesh.demo`: 16 statements and 11 questions covering the nine required cases, 33 checks |
| Tests | 209 passing, offline, no keys (`.venv/bin/python -m pytest -q`, about 3 seconds) |
| Docs | README, ARCHITECTURE (formulas and 34 recorded decisions), RESEARCH (prior art), CLAUDE, this file |

### How it was verified

- `pytest`: 209 passed on Python 3.14.10, SQLAlchemy 2.1, Pydantic 2, with no network.
- `python -m memorymesh.demo`: 33 of 33 checks, exit code 0.
- `tests/test_demo_e2e.py` asserts the final database state directly, and includes a test
  that a deliberately wrong expectation makes the report fail.
- UI, by hand in a browser against a running server: page load, **Load demo scenario**,
  graph rendering with status colours, the claim detail panel (opened from a link in the
  Decisions tab), and an example question in the Ask tab.

### Not verified. Check these before relying on them.

- **LLM paths have never called a real API.** `AnthropicClient`, `OpenAIClient`,
  `LLMExtractor`, `LLMConflictJudge` and `OpenAIEmbedder` are tested only with a stubbed
  HTTP function. Request formats may need adjusting. No model id is built in.
- **Postgres** has not been run. The code uses portable SQLAlchemy, but that is untested.
- **Python 3.12 and 3.13** are allowed by `pyproject.toml` but only 3.14 was available.
- **UI interactions not exercised in the browser**: clicking a node directly on the graph
  canvas, the conflict **Keep A / Keep B / Both** buttons, the **Add** form, the Sources
  toggle and **Clear memory**. The endpoints behind them are covered by `tests/test_api.py`;
  the JavaScript is not covered by any automated test.
- **`pip install -e ".[dev]"` from a clean checkout** on another machine.

## Known limitations

Behaviour (deliberate simplifications; each is noted under "Decisions" in ARCHITECTURE.md):

1. **Conflicts are never resolved automatically.** Example: Berlin from one source against
   Munich from three leaves both contested (confidence about 0.41 and 0.59) until someone
   calls `POST /conflicts/{id}/resolve`.
2. **Rejected claims do not accumulate.** Five independent weak sources saying the same
   thing are each rejected on their own; their support is never combined. A rejected
   claim is never revived.
3. **Thresholds are hand-picked, not calibrated**: reject ratio 0.5, established 0.7,
   minimum credible strength 0.3, contradiction weight 0.5, half-lives, ranking weights,
   default source reliabilities.
4. **Source reliability is static.** It is set the first time a source name is seen and
   is not updated from the source's track record.
5. **Dependencies are checked against the current value only**, at the record time of
   the decision that triggered the check. A change dated in the future is not re-checked
   when that date arrives, and staleness is not computed per historical window.
6. **Bounded retroactive inserts do not split a contested or refined predecessor.**
7. **Scope matching is exact.** There is no hierarchy (for example `eu-west` inside `eu`),
   and a claim in a different scope never conflicts.

Extraction and language:

8. **The rule-based extractor knows a fixed set of sentence shapes**: versions of Python,
   Postgres and Node; office location; team and department; supported libraries; spoken
   languages; birthplace; and "X's attribute is value". Only the version patterns have a
   bounded form ("briefly ran ... in April 2025"). Anything else is logged as UNPARSED
   and not stored. No coreference ("it", "the server"), no negation ("no longer uses").
9. **Entity resolution is exact** after normalising case, spacing and punctuation, plus
   declared aliases. No fuzzy or semantic matching.
10. **The question parser** handles one entity, one predicate (by keyword), one date and
    one scope per question.
11. **The hashing embedder is lexical.** The predicate-matching threshold (0.72) separates
    near-variants (0.74 to 0.83) from the closest wrong pair measured (0.65), a thin margin.

Engineering:

12. **Not built for scale.** `decisions_for_claim` scans the whole decision log, alias
    lookup scans all entities, the graph is rebuilt in full on each `/graph` and
    `/claims/{id}` request, and record-time queries run one revision query per claim.
    All fine at demo size.
13. **No concurrency control** around ingestion. Two simultaneous writes to the same slot
    could interleave. SQLite is single-writer.
14. **No authentication, no tenants, no schema migrations.**
15. **The demo clock is process-wide.** After `/demo/run` every client sees 2025-09-01
    until reset or restart.
16. **Graph layout** gets crowded for an entity with many claims (Server A in the demo).
    Nodes can be dragged. The graph library loads from a CDN.
17. **The workspace is not a git repository yet**, and there is no CI or container file.

## Next steps, in priority order

### Before submission (deadline 6 December)

1. **`git init`, commit, push to GitHub.** `.gitignore` is in place.
2. **Record the demo video.** Suggested path: `python -m memorymesh.demo` in a terminal,
   then the UI: Load demo scenario → click the 3.10 claim (timeline and revisions) → ask
   the March and May 1 questions → Conflicts tab, resolve Alice → Add tab, ingest a new
   statement and watch the decision.
3. **Read the code you will be asked about.** Start with `engine/rules.py` (250 lines),
   `engine/temporal.py`, `engine/confidence.py`, then `engine/pipeline.py`.
4. **Review the README "Tools and third-party technology" section** so the AI-assistance
   disclosure is accurate for everything used by submission time.

### Highest value next

5. **Agent integration.** Nothing in the repository is an agent yet; MemoryMesh is the
   memory an agent would use. Add a thin tool layer (`remember(text, source)`,
   `recall(question)`, `explain(claim_id)`) and either an MCP server or a small chat
   loop that uses it, so the demo shows an agent answering differently because of a
   supersession or a conflict. Start from `IngestionPipeline.ingest` and `QueryService.ask`.
6. **Evaluation benchmark.** Build a labelled set of statement sequences with the
   expected decision for each, and report precision and recall per action, for the
   rule-based extractor and, when keys are available, the LLM extractor. This turns "it
   works on the demo" into a measured claim. `demo/run.py` already compares expected and
   actual decisions; generalise it. Report only numbers that were actually measured.
7. **Run the LLM paths for real.** Set `MEMORYMESH_EXTRACTOR`, `MEMORYMESH_LLM_MODEL` and
   a key, ingest free-form text, and fix whatever the stubs did not catch in
   `extraction/llm.py`. Add retries and a timeout policy. Keep tests offline by recording
   responses.
8. **LLM-based conflict judgment, kept behind the rules.** Extend `ConflictJudge` beyond
   rule 8: for example to decide whether two different strings are the same value
   ("Postgres 16" and "PG16"; "Munich" and "München"), or whether a statement is a
   negation. Log the judge's verdict in `decision_log.reason`. The deterministic path
   stays the default.
9. **Automatic conflict resolution policy.** When one side's support exceeds the other's
   by a margin for the same period, resolve in its favour and log it as a rule
   (`resolve_dominant_evidence`). Also let support for a rejected value accumulate so
   that enough independent weak sources can re-open it. Both need tests for order
   independence.

### After that

10. **Postgres and pgvector.** Run the suite against Postgres, add Alembic migrations,
    store claim embeddings in pgvector, and replace the in-Python scans listed under
    limitation 12 with queries and indexes. Swap `HashingEmbedder` for real embeddings
    and re-tune the 0.72 threshold.
11. **Multi-agent shared memory with per-agent trust.** Add an agent or tenant id to
    sources and claims, a trust score per agent that feeds `evidence_strength`, and
    learned reliability: raise or lower a source's reliability when its claims are
    corroborated, superseded early, or lose a conflict.
12. **Consolidation and summarisation.** Periodically merge long supersession chains into
    a summary claim with DERIVED_FROM edges, and archive old revisions, without breaking
    the "never hard-delete" invariant or record-time queries.
13. **Richer extraction**: negation and retraction ("no longer"), bounded forms for all
    predicates, coreference across sentences, relative dates ("last week").
14. **Scope hierarchy** and scoped dependencies (`eu-west` within `eu`).
15. **Temporal dependencies**: evaluate conditions per validity window and schedule
    re-checks for future-dated changes.
16. **UI**: per-entity timeline view, a time slider for as-of queries, a layout that
    separates each entity's claims, and browser tests.
17. **Operations**: authentication, a Dockerfile, CI running `pytest`, and locking or
    serialisable transactions around ingestion.
