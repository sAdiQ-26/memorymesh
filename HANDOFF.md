# HANDOFF

State of MemoryMesh on 6 December 2026 (submission day), for whoever continues it. Read
`CLAUDE.md` first for how to run things and the invariants.

## What is done

The base version (milestones M1 to M7) was complete on 5 December. On 6 December it was
verified, put under git, hardened and extended. Nothing was rebuilt.

| Area | State |
|---|---|
| Data model | 9 tables: entities, sources, claims, claim_evidence, claim_revisions, edges, conflicts, dependencies, decision_log |
| Extraction | Rule-based extractor (no key). LLM extractor and conflict judge for Anthropic and OpenAI behind interfaces, selected by environment variables |
| Entity resolution | Case, spacing, punctuation and a leading "the" ignored; letters of every script kept; declared aliases |
| Predicate matching | Exact name, alias, then embedding similarity ≥ 0.72 **and** shared distinctive words |
| Conflict engine | 12 ordered, named, pure rules covering ADD, CORROBORATE, SUPERSEDE, RETROACTIVE_INSERT, REFINE, COEXIST, CONTRADICT, REJECT |
| Weak support | Rejected weak statements of the same value pool their independent support (noisy-OR) and can contest a claim; rejected rows are kept |
| Auto-resolution | Opt-in `resolve_dominant_evidence` (lead ≥ 0.15 in support), logged as a RESOLVE decision; off by default |
| Temporal | Half-open windows, one insertion algorithm, bounded inserts split and resume the predecessor, result independent of arrival order |
| Confidence | Reliability × extraction confidence, noisy-OR across independent sources, contradiction penalty, read-time decay |
| Dependencies | Condition-based, transitive staleness, cleared when the condition holds again; re-checked before every ingest, so future-dated changes take effect on time |
| Retrieval | Current truth, as-of valid time, as-of record time, history, profile, natural-language questions, ranking |
| API | 17 endpoints (FastAPI), including manual conflict resolution, dependency recheck, graph export, audit log. Writes are serialised by a lock |
| Agent tools | `remember`, `recall`, `explain` with JSON tool schemas; `python -m memorymesh.agent` chat loop and `--demo` script |
| Benchmark | `eval/`: 42 labelled sequences, 86 statements, precision and recall per action |
| UI | One static page: graph coloured by status, claim detail with provenance, decisions and revisions, Ask with a time slider, conflicts, decisions, add, demo |
| Demo | `python -m memorymesh.demo`: 16 statements and 11 questions covering the nine required cases, 33 checks |
| Tests | 453 passing, offline, no keys (`.venv/bin/python -m pytest -q`, about 9 seconds) |
| Git | Local repository on `main`, no remote. Nothing secret committed (`.env*` ignored except `.env.example`) |
| Docs | README, ARCHITECTURE (formulas and 40 recorded decisions), RESEARCH, CLAUDE, this file, `eval/README.md` |

### Fixed on 6 December (each with tests)

1. **False predicate merges.** With the lexical embedder, `uses_ruby_version`,
   `uses_go_version`, `uses_mongo_version` and others scored 0.72 to 0.77 against
   `uses_node_version` and were filed under Node. A distinctive-word guard now blocks them.
   The docs had claimed the closest wrong match was 0.65; it was 0.766.
2. **Non-ASCII entity names.** "München" merged with "Mnchen", and an all-non-ASCII name
   got an empty key and a new entity on every mention. The question parser could not find
   such names either.
3. **Concurrent ingestion.** Two simultaneous requests for a new entity both created it
   and one failed with an IntegrityError (HTTP 500). Reproduced, then fixed with a lock.
4. **Rejected weak support never accumulated** (now pooled), **conflicts could never be
   settled automatically** (now an opt-in policy), **future-dated changes were never
   re-checked** (now re-checked before every ingest and by `POST /dependencies/recheck`).

### How it was verified

- `pytest`: 453 passed on Python 3.14.10, SQLAlchemy 2.1, Pydantic 2, with no network.
- New tests were checked against the old code or with the new code disabled: the entity
  and parser tests fail on the old code, the pooling and auto-resolution permutation tests
  fail when either mechanism is disabled (84 and 92 failures), and the concurrency test
  fails 3 of 3 times without the lock.
- `python -m memorymesh.demo`: 33 of 33 checks, exit code 0, output unchanged (14 claims,
  17 decision rows).
- API, live on a scratch database: `/health`, `POST /demo/run` (33/33), current Python for
  Server A = 3.12, as of 2025-03-01 = 3.10, believed on May 1 = 3.10.
- `python -m eval.run`: core 60/60, paraphrase 13/26 (see `eval/README.md`).
- UI, by hand in a browser: page load, **Load demo scenario**, graph rendering, Ask, and
  the time slider (Mar 6 → 3.10, Apr 15 → 3.11, May 1 known then → 3.10 active, May 1
  today → 3.10 resumed), including a real mouse click on the slider. Earlier: the claim
  detail panel.

### Not verified. Check these before relying on them.

- **LLM paths have never called a real API.** No key or model id was available.
  `AnthropicClient`, `OpenAIClient`, `LLMExtractor`, `LLMConflictJudge` and
  `OpenAIEmbedder` are tested only with a stubbed HTTP function.
- **Postgres** has not been run.
- **Python 3.12 and 3.13** are allowed by `pyproject.toml` but are not installed on the
  development machine; only 3.14.10 was tested.
- **UI interactions not exercised in the browser**: clicking a node directly on the graph
  canvas, the conflict **Keep A / Keep B / Both** buttons, the **Add** form, the Sources
  toggle and **Clear memory**. The endpoints behind them are covered by `tests/test_api.py`;
  the JavaScript has no automated tests (no browser test tool is installed).
- **`pip install -e ".[dev]"` from a clean checkout** on another machine.
- **Auto-resolution with three or more claims in one slot** is handled (a conflict whose
  other side is already retracted is settled for the remaining side) but only the
  two-value case has order-independence tests.

## Known limitations

Behaviour (deliberate simplifications; each is noted under "Decisions" in ARCHITECTURE.md):

1. **Automatic conflict resolution is opt-in and uses a hand-picked margin (0.15).**
   Without it, Berlin from one source against Munich from three stays contested until
   someone calls `POST /conflicts/{id}/resolve`.
2. **Pooling needs a covering window.** Earlier rejected claims are pooled only if their
   window contains the new statement's start. Same-value statements with later starts
   are not pooled backwards.
3. **Thresholds are hand-picked, not calibrated**: reject ratio 0.5, established 0.7,
   minimum credible strength 0.3, contradiction weight 0.5, dominance margin 0.15,
   half-lives, ranking weights, default source reliabilities.
4. **Source reliability is static.** It is set the first time a source name is seen.
5. **Dependencies are evaluated against the value valid at one instant** (the record time
   of the triggering write). Staleness is not computed per historical window, and a
   future-dated change is noticed only at the next write or recheck call, not by a
   scheduler.
6. **Bounded retroactive inserts do not split a contested or refined predecessor.**
7. **Scope matching is exact.** No hierarchy (`eu-west` inside `eu`); a claim in a
   different scope never conflicts.

Extraction and language:

8. **The rule-based extractor knows a fixed set of sentence shapes**: versions of any
   one-word capitalised product (ARCHITECTURE Decision 49); office location; team and department; supported libraries; spoken
   languages; birthplace; and "X's attribute is value". Only the version patterns have a
   bounded form. Anything else is logged as UNPARSED. Measured: 13 of 26 paraphrased
   statements handled (`eval/README.md`).
9. **No negation or retraction from text** ("no longer uses"). Left out on purpose: a
   negation that arrives before the fact it negates has nothing to retract, and the fact
   would then be believed, so the result would depend on arrival order (invariant 10).
   Doing it properly needs stored negative claims that the rules reconcile like any other.
10. **No coreference** ("it", "the server").
11. **Entity resolution is exact** after normalisation, plus declared aliases. No fuzzy or
    semantic matching; accents are not folded ("Zürich" ≠ "Zurich").
12. **The question parser** handles one entity, one predicate (by keyword), one date and
    one scope per question.
13. **The hashing embedder is lexical.** Predicate matching relies on a word guard plus a
    0.72 threshold; the weakest true variant measured scores 0.741.

Engineering:

14. **Not built for scale.** `decisions_for_claim` and the pooling eligibility check scan
    the decision log, alias lookup scans all entities, the graph is rebuilt in full on
    each `/graph` and `/claims/{id}` request, every ingest re-checks every dependency, and
    record-time queries run one revision query per claim. All fine at demo size.
15. **One process.** The write lock is in-process; several uvicorn workers would not share
    it. SQLite is single-writer anyway.
16. **No authentication, no tenants, no schema migrations.**
17. **The demo clock is process-wide.** After `/demo/run` every client sees 2025-09-01
    until reset or restart. Documented in the README and shown as "Simulated today" in the
    UI; deliberately not changed on submission day.
18. **Graph layout** gets crowded for an entity with many claims (Server A in the demo).
    The graph library loads from a CDN.
19. **No CI, no container file, no remote repository.**

## Next steps, in priority order

### Before submission (today)

1. **Push to GitHub** if the submission needs a link: create an empty repository, then
   `git remote add origin <url>` and `git push -u origin main`. Check the commit author
   (`git log --format='%an <%ae>' | sort -u`) is what you want public first.
2. **Record the demo video.** Click path below.
3. **Read the code you will be asked about**: `engine/rules.py`, `engine/temporal.py`,
   `engine/confidence.py`, then `engine/pipeline.py` (`_apply`, `_pooled_support`,
   `_auto_resolve`).
4. **Check the README "Tools and third-party technology" section** is accurate.

### Demo video click path (about 4 minutes)

1. Terminal: `.venv/bin/python -m memorymesh.demo`, scroll to "33 of 33 checks passed".
2. Terminal: `.venv/bin/python -m memorymesh.agent --demo`, point at the same question
   answered "nothing", then 3.10, then 3.12, then 3.12 with the rumour rejected, then
   Alice contested.
3. Terminal: `.venv/bin/python -m eval.run | head -20`, show core 60/60 and paraphrase
   13/26 and say why the second number is the honest one.
4. Browser: `.venv/bin/python -m memorymesh.api`, open http://127.0.0.1:8000, press
   **Load demo scenario**.
5. Click the 3.10 claim of Server A: timeline, decisions and revisions.
6. Ask tab: "What Python version does Server A use?". Drag the **time slider** back to
   March (3.10), mid-April (3.11, the late log), May 1 (3.10); tick **only what was known
   then** at May 1 to show what the system believed before the late log arrived.
7. Conflicts tab: resolve Alice (Keep A or Keep B) and show the RESOLVE row in Decisions.
8. Add tab: ingest "Server A migrated to Python 3.13." from `deploy log` / `log` and watch
   SUPERSEDE and the legacy-auth-lib staleness follow-up.

### Highest value next

5. **Run the LLM paths for real and benchmark them.** Set `MEMORYMESH_EXTRACTOR`,
   `MEMORYMESH_LLM_MODEL` and a key, run `python -m eval.run --env-extractor`, fix what the
   stubs did not catch in `extraction/llm.py`, add retries and a timeout policy, keep
   tests offline by recording responses. Report only measured numbers.
6. **MCP server** around `memorymesh/agent/tools.py` so Claude Desktop or another agent can
   use the memory directly. Needs the `mcp` package (a new dependency; ask first).
7. **Negation as stored negative claims** (limitation 9), reconciled by the rules so that
   order independence holds.
8. **Grow the benchmark** with statements written by someone other than the rule author,
   and measure the LLM extractor against it.
9. **LLM-based conflict judgment, kept behind the rules**: same-value detection ("PG16"
   and "Postgres 16", "Munich" and "München"), logged in `decision_log.reason`.

### After that

10. **Postgres and pgvector**, Alembic migrations, indexes replacing the scans in
    limitation 14; swap `HashingEmbedder` for real embeddings and re-tune 0.72.
11. **Learned source reliability and multi-agent trust**: an agent or tenant id on sources
    and claims, reliability updated from track record.
12. **Consolidation**: summarise long supersession chains without breaking record-time
    queries or the never-delete invariant.
13. **Scope hierarchy**, scoped and per-window dependencies, a scheduler for future-dated
    changes.
14. **UI**: a layout that separates each entity's claims, browser tests.
15. **Operations**: authentication, Dockerfile, CI running `pytest` and `eval.run`.
