# CLAUDE.md

Guide for an AI assistant (or a new developer) continuing work on MemoryMesh.
Read this first, then `docs/dev/HANDOFF.md` for what to do next, and `ARCHITECTURE.md` for the
design and formulas.

## What this is

MemoryMesh is a conflict-aware long-term memory for AI agents. Each incoming statement is
turned into atomic claims, compared with what is already believed, and given one decision
(ADD, CORROBORATE, SUPERSEDE, RETROACTIVE_INSERT, REFINE, COEXIST, CONTRADICT, REJECT) by
an ordered list of deterministic rules. Claims have a validity window, provenance,
confidence, and dependencies. Queries can ask what is true now, what was true at a past
time, and what the system believed at a past time.

It is a hackathon entry (SpectoV National Hackathon '26, AI track, SNH-AI-03). The owner
must be able to explain every part of it, and results must not be fabricated. Keep the
code plain and the claims in the docs true.

## Run and test

```bash
python3 -m venv .venv && .venv/bin/pip install -e ".[dev]"   # first time only

.venv/bin/python -m pytest -q            # all tests; must pass offline, no API keys
.venv/bin/python -m pytest tests/test_conflict_engine.py -q
.venv/bin/python -m memorymesh.demo      # demo report; exits 1 if an expectation fails
.venv/bin/python -m eval.run             # decision benchmark (precision/recall per action)
.venv/bin/python -m eval.latency         # request latency at 25/100/250 claims
.venv/bin/python -m memorymesh.agent --demo   # scripted agent conversation over the tools
.venv/bin/python -m memorymesh.api       # API + UI at http://127.0.0.1:8000 (docs at /docs)
```

There is no linter or formatter configured. Line length in the existing code is ≤ 100.

## Architecture map

Flow: `IngestionPipeline.ingest` → `Extractor.extract` → entity resolution → load slot →
`ConflictEngine.decide` (rules) → `_apply` (writes) → `DependencyManager.reevaluate_slot`.

| To change... | Edit |
|---|---|
| What a decision is, in which order rules run | `memorymesh/engine/rules.py` (`RULES`) |
| Opt-in auto-resolution policy | `rules.py` (`resolve_dominant_evidence`), applied in `pipeline.py` (`_auto_resolve`) |
| Pooling of weak support from rejected claims | `pipeline.py` (`_pooled_support`, `_absorb_pooled`), judged by rule 8 (`reject_low_credibility`) |
| What the rules can see | `memorymesh/engine/types.py` (`RuleContext`, `Candidate`, `Decision`) |
| How a decision is written to the database | `memorymesh/engine/pipeline.py` (`_apply` and helpers) |
| Timeline arithmetic (clip, split, resume) | `memorymesh/engine/temporal.py` (`plan_insertion`, pure) |
| Confidence formulas | `memorymesh/engine/confidence.py` |
| Staleness | `memorymesh/engine/dependencies.py` (`recheck_all` runs before every ingest) |
| Predicates (cardinality, half-life, value type, query keywords) | `memorymesh/core/predicates.py` (`DEFAULT_SPECS`) |
| Sentence patterns understood without an LLM | `memorymesh/extraction/rule_based.py` |
| LLM extraction and the conflict judge | `memorymesh/extraction/llm.py`, selection in `extraction/__init__.py` |
| Tables and enums | `memorymesh/core/models.py` |
| Query behaviour, answer text, abstention, staleness at a past date | `memorymesh/retrieval/query.py` |
| Question parsing (first person, "favourite", product versions) | `memorymesh/retrieval/nl_parser.py` |
| Ranking constants, relevance floor (0.65), search shortlist (50) | `memorymesh/retrieval/ranking.py`; word-vector cache in `retrieval/embeddings.py` |
| Per-segment outcomes, retry of a segment not understood | `pipeline.py` (`ingest`, `retry_unparsed`), `core/schemas.py` (`Outcome`) |
| Workspaces (real and demo), per-workspace write lock | `memorymesh/api/workspace.py`, `api/deps.py` |
| API routes | `memorymesh/api/routes/*.py`; response shapes in `core/schemas.py` and `api/serializers.py` |
| Graph export | `memorymesh/graph/graph_store.py` |
| UI | `memorymesh/ui/` (`index.html`, `app.js`, `style.css`; no build step) |
| Demo | `memorymesh/demo/scenario.yaml`, runner in `memorymesh/demo/run.py` |
| Agent tools (remember, recall, explain) and chat loop | `memorymesh/agent/tools.py`, `memorymesh/agent/chat.py` |
| Benchmark cases and scoring | `eval/cases.yaml`, `eval/run.py`; numbers in `eval/README.md` |
| Extraction dev set, retrieval sets | `eval/extraction_dev.yaml`, `eval/questions_dev.yaml` (`questions_test.yaml`: run once, do not tune on it) |
| Held-out sets (run once each, never re-run as official) | `eval/heldout.py`; graded results in `eval/heldout_results.md`, `eval/heldout_v2_results.md`. Never read the `.jsonl` item files while writing rules |
| Design decisions as ADRs; demo script; final report | `docs/adr/`, `docs/DEMO_SCRIPT.md`, `docs/FINAL_REPORT.md` |

Tests mirror the modules: `test_extraction`, `test_temporal`, `test_conflict_engine`,
`test_confidence`, `test_dependencies`, `test_retrieval`, `test_graph`, `test_api`,
`test_models`, `test_demo_e2e`, `test_predicate_matching`, `test_agent`, `test_eval`,
`test_negation_and_hedging`, `test_any_product`, `test_demo_isolation`,
`test_ingest_outcomes`. Shared fixtures are in `tests/conftest.py`
(`ingest(text, source_key, when)` is the main one).

## Invariants. Do not break these.

The same ten are in `ARCHITECTURE.md` (§1, "Invariants"). Keep the two lists identical.

1. **Claims are never hard-deleted.** Superseded, rejected and retracted claims stay in
   the table. The only deletion in the codebase is `reset_db` (demo reset, tests).
2. **Every state change writes a `decision_log` row** with the rule name and a
   human-readable reason. Ingest, staleness changes and manual resolutions all do.
3. **Every change to a claim's window, status, confidence or stale flag appends a
   `claim_revisions` row** (call `store.snapshot`). Record-time queries depend on it.
4. **All tests pass offline with no API keys.** The demo and every test use
   `RuleBasedExtractor` and `HashingEmbedder`. Never make a test call a real API.
5. **The rules decide.** An LLM may extract claims and may act as `ConflictJudge` on
   same-period contradictions. It must not write to the database or pick the action
   anywhere else. If you add LLM judgment, add it behind an interface and keep the
   deterministic path as the default.
6. **Stored confidence is recomputed** from evidence and open conflicts
   (`confidence.recompute`), never incremented. Time decay is applied at read time only
   and never written back.
7. **The database is the source of truth.** The networkx graph is rebuilt from the
   `edges` table and is never written to.
8. **Datetimes are naive UTC; windows are half-open** `[valid_from, valid_to)`. Convert
   input with `timeutil.to_naive_utc`.
9. **Rules are pure functions.** They read a `RuleContext` and return a `Decision`. All
   writes happen in the pipeline.
10. **The final timeline does not depend on arrival order.** The permutation test in
    `tests/test_conflict_engine.py` guards this.

## Conventions

- Python 3.12+, type hints, `from __future__ import annotations`. SQLAlchemy 2.0-style
  (`select`, `session.scalars`). Pydantic v2.
- Use the injectable `Clock`; do not call `datetime.now()` or `utcnow()` in engine or
  retrieval code. Tests and the demo use `FixedClock`.
- Enum values are stored as strings; compare with `.value`.
- No placeholder functions, no TODO stubs in core logic, no tests that pass without
  asserting. If something is not implemented, leave it out and list it in `docs/dev/HANDOFF.md`.
- When a design choice is ambiguous, pick the simplest robust option and add it to the
  "Decisions" section of `ARCHITECTURE.md`.
- When you add a rule: add it to `RULES` at a deliberate position, give it a summary,
  write unit tests for when it fires and when it does not, and update the rule table in
  `ARCHITECTURE.md`.
- When you add a predicate: add a `PredicateSpec` with keywords (for the question
  parser), and an extraction pattern if the rule-based extractor should understand it.
- When you change demo behaviour: `tests/test_demo_e2e.py` asserts the final database
  state independently of `scenario.yaml`. Update both, deliberately.
- When you change extraction or rules: `tests/test_eval.py` pins the benchmark numbers
  published in `eval/README.md`. Re-run `python -m eval.run` and update both. Never edit
  a label in `eval/cases.yaml` to match the output; a label says what is correct.
- Keep the README section "What has and has not been verified" honest.

## Things that will surprise you

- There is no module-level FastAPI `app`. Use `create_app()` or
  `uvicorn memorymesh.api.main:create_app --factory`.
- The API has two workspaces (`api/workspace.py`): the real one, and an in-memory demo
  one chosen by the header `X-MemoryMesh-Workspace: demo`. No header always means the
  real workspace. `/demo/run` and `/demo/reset` only touch the demo workspace, whose clock
  is fixed at the scenario's 2025-09-01; the real workspace keeps its own clock.
- A bounded retroactive insert creates two claims from one decision: the inserted claim
  (`new_claim_id`) and a continuation of the predecessor (listed in `affected_claim_ids`).
- "Stale" is a flag on a claim, not a status. The UI and graph show it as a status via
  `graph_store.display_status`.
- A claim in a different scope never conflicts, even "no scope" next to "staging".
- The hashing embedder is lexical. The 0.72 predicate-matching threshold was tuned for it
  and has a thin margin (weakest true variant 0.741). Wrong products score up to 0.766
  against `uses_node_version`; only the distinctive-word guard in
  `PredicateRegistry.canonical` keeps them apart. `tests/test_predicate_matching.py` pins
  the scores; re-measure if you swap in real embeddings. A name of the form
  `uses_<product>_version` never reaches the embedder (Decision 49).
- Every ingest first re-checks all dependencies at its record time
  (`DependencyManager.recheck_all`), so MARK_STALE rows can appear on an unrelated ingest
  when a future-dated change's date has passed.
- A rejected claim is never revived. When pooled support lets a value through, a new
  claim is created with copies of the earlier evidence and `DERIVED_FROM` edges; the
  rejected rows stay rejected. Claims retracted by hand are never pooled.
- `MEMORYMESH_AUTO_RESOLVE=1` (or `IngestionPipeline(auto_resolve=True)`) turns on
  automatic conflict resolution. It is off in tests and the demo unless a test enables it.
- API write routes hold their workspace's lock (`Depends(get_write_lock)`) until commit.
  Any new write route must too.
- `.env` files are not loaded automatically; variables must be in the process environment.
- pytest prints one deprecation warning from Starlette's test client about `httpx`. It is
  harmless.
