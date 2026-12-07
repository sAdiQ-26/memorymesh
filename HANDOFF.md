# HANDOFF

State of MemoryMesh on 7 December 2026, after the v2 sprint and the seven audit V2
fixes, for whoever continues it. Read `CLAUDE.md` first for how to run things and the invariants.
`docs/FINAL_REPORT.md` explains what changed after the independent evaluation and why.

## Where the work is

- Branch `main` on GitHub (`https://github.com/sAdiQ-26/memorymesh`). `memorymesh-v2`
  was fast-forwarded into it; the audit fixes (`5b5aee7` to `c1f97e8`) followed on `main`.
- One commit per item; `git log --oneline 9a398f0..main` lists them.
- The held-out item files (`eval/heldout_sadiq.jsonl`, `eval/heldout_v2_sadiq.jsonl`) are
  gitignored on purpose. Their graded results and the v2 trace are committed.
- `MemoryMesh-technical-evaluation.pdf` (the first evaluation, 70/100) and
  `MemoryMesh-V2-Evaluation.pdf` (the second audit, 75/100 for `f1f0ad1`) are at the repo
  root and untracked on purpose.

## What is done

| Area | State |
|---|---|
| Data model | 9 tables: entities, sources, claims, claim_evidence, claim_revisions, edges, conflicts, dependencies, decision_log. `claim_evidence` has 5 nullable v2 columns (method, hedged, span start and end, message ref), added to older databases by `init_db` |
| Extraction | Rule-based extractor (no key): clause splitting, first person as `user`, negation, hedging, relative dates, versions of any capitalised product, homes and offices with D5 rules, employers, teams, preferences with a use, "favourite X is Y". Subject, value and place checks turn a doubtful read into "not understood". LLM extractor and conflict judge behind interfaces, never run for real |
| Outcomes | Every sentence and clause gets an outcome and a decision-log row; partial input is reported; a failed segment can be retried (`POST /ingest/retry/{id}`) |
| Entity resolution | Case, spacing, punctuation and a leading "the" ignored; letters of every script kept; declared aliases |
| Predicate matching | Exact name, alias, `uses_<product>_version` by pattern, then embedding similarity ≥ 0.72 **and** shared distinctive words |
| Conflict engine | 14 ordered, named, pure rules covering ADD, CORROBORATE, SUPERSEDE, RETROACTIVE_INSERT, REFINE, COEXIST, CONTRADICT, REJECT, END |
| Negation | END closes the matching claim; no match logs `negation_nothing_to_close`; "never" logs `negation_not_applied` (ADR 0006). A negation is never stored as a fact |
| Hedging | A hedged statement against a firmer claim is CONTRADICT (disputed), never SUPERSEDE |
| Weak support | Rejected weak statements of the same value pool their independent support (noisy-OR) and can contest a claim; rejected rows are kept |
| Conflicts | Manual resolution; opt-in `resolve_dominant_evidence`; a retracted claim leaves every conflict it was in (three-way consistency) |
| Temporal | Half-open windows, one insertion algorithm, bounded inserts split and resume the predecessor, result independent of arrival order (for positive claims) |
| Confidence | Reliability × extraction confidence, noisy-OR across independent sources, contradiction penalty, read-time decay |
| Dependencies | Condition-based, transitive staleness, cleared when the condition holds again; re-checked before every ingest; kept on corroboration; judged at the date asked about when a question names one |
| Retrieval | Every parsed constraint kept on every path; an unknown named subject abstains; word-coverage relevance with a floor of 0.65, at most 50 claims scored (trigram shortlist) and word vectors cached; abstains with a reason; answers carry question type, evidence and uncertainty |
| API | 17 paths. Two workspaces: real (default) and an in-memory demo chosen by a header. One write lock per workspace |
| Agent tools | `remember`, `recall`, `explain` with JSON tool schemas; `python -m memorymesh.agent` chat loop and `--demo` script |
| Benchmarks | Decision benchmark (86 statements), extraction dev set (76 items), retrieval validation and test sets (33 questions each), two held-out sets (30 items each, run once) |
| UI | One static page: workspace badge, Load demo / Exit demo, graph coloured by status, claim detail with provenance, decisions and revisions, Ask with abstention reasons and a time slider, conflicts, decisions with Retry, Add with per-segment outcomes, demo |
| Demo | `python -m memorymesh.demo`: 16 statements and 11 questions covering the nine required cases, 33 checks |
| Tests | 800 passing, offline, no keys (`.venv/bin/python -m pytest -q`, about 16 seconds) |
| Docs | README, ARCHITECTURE (formulas and 61 numbered decisions), `docs/adr/`, `docs/DEMO_SCRIPT.md`, `docs/FINAL_REPORT.md`, `docs/INTERVIEW_QA.md`, RESEARCH, CLAUDE, this file, `eval/README.md` |

## How it was verified (7 December 2026, at `c1f97e8`)

| Command | Result |
|---|---|
| `.venv/bin/python -m pytest -q` | 800 passed |
| `.venv/bin/python -m memorymesh.demo` | 33 of 33 checks, exit 0 |
| `.venv/bin/python -m eval.run` | core 59/60, paraphrase 15/26, all 74/86 |
| `.venv/bin/python -m eval.extraction` | 76/76 (development set) |
| `.venv/bin/python -m eval.questions` | 33/33 (validation set) |
| `.venv/bin/python -m eval.latency` | search 3.30 / 6.16 / 9.01 ms at 25 / 100 / 250 claims (median of 7) |
| Held-out v1, run once at `ced330b` | 7/30 strict PASS (`eval/heldout_results.md`) |
| Held-out v2, run once at `e962e50` | 9/30 strict PASS (`eval/heldout_v2_results.md`) |
| Retrieval test set, run once at `cc0d819` | 33/33 (`eval/README.md`) |

- For item 5, the post-hoc fixes and the audit fixes (Decisions 49 to 61), each new piece
  was switched off in turn and the full suite run ("mutation checks"). Every piece that
  changes behaviour made at least one test fail; two speed-only pieces of Decision 60 are
  covered by the latency numbers.
- The UI was checked in a browser against a scratch database during the sprint, most
  recently after items 5d and 5e and Decision 50. No console errors were seen.

### Not verified. Check these before relying on them.

- **LLM paths have never called a real API.** No key or model id was available.
  `AnthropicClient`, `OpenAIClient`, `LLMExtractor`, `LLMConflictJudge` and
  `OpenAIEmbedder` are tested only with a stubbed HTTP function.
- **Postgres** has not been run. **Python 3.12 and 3.13** are allowed but not tested.
- **The JavaScript has no automated tests** (no browser test tool is installed).
- **`pip install -e ".[dev]"` from a clean checkout** on another machine.
- **Auto-resolution with three or more claims in one slot** has unit tests but only the
  two-value case has order-independence tests.

## Known limitations

Behaviour (deliberate simplifications; each is noted under "Decisions" in ARCHITECTURE.md):

1. **Automatic conflict resolution is opt-in and uses a hand-picked margin (0.15).**
2. **Pooling needs a covering window.** Earlier rejected claims are pooled only if their
   window contains the new statement's start.
3. **Thresholds are hand-picked, not calibrated**: reject ratio 0.5, established 0.7,
   minimum credible strength 0.3, contradiction weight 0.5, dominance margin 0.15,
   half-lives, ranking weights, default source reliabilities, relevance floor 0.65 (tuned
   on 33 validation questions, only 8 of which use the search path).
4. **Source reliability is static.** It is set the first time a source name is seen.
5. **Stored staleness is about the present.** A question that names a date is re-checked
   at that date (ADR 0013). `history` lists claims with their current flags. A
   future-dated change is noticed at the next write or recheck call, not by a scheduler.
6. **Ingesting with a record time earlier than the last one** (a backdated import) can
   clear stale flags, because `recheck_all` runs at that earlier time. Record-time
   queries use the last revision written (Decision 61), so 3.10 and 3.12 are no longer
   both active, but a backdated write's revision can carry a window end learned after
   the cutoff. Imports should be in record order.
7. **A negation that arrives before the fact it denies** has nothing to close
   ("nothing to close" is logged). If the fact arrives later, it is believed. Invariant
   10 (order independence) holds for positive claims, not for negations.
8. **Bounded retroactive inserts do not split a contested or refined predecessor.**
9. **Scope matching is exact.** No hierarchy (`eu-west` inside `eu`). A preference with no
   use ("Rita prefers tea") is its own scope and shares one slot with every other
   preference without a use.

Extraction and language (the main limit: most held-out failures are here):

10. **The rule-based extractor knows a fixed set of sentence shapes** (README lists
    them). Not understood, among others:
    - "is settled in", "renting a flat in", "has been with X since", "started a new job
      at", "go with" after "For …";
    - a leading phrase before the subject ("On Fridays I …", "Someone told me Meera …");
    - lowercase or two-word product names, "has been on X since", a switch between two
      products ("migrated from MySQL to Postgres").
11. **Pronouns across sentences are not resolved.** "She moved to Pune" is reported as
    ambiguous, not stored. Inside one sentence, "and it" continues the subject.
12. **Place check trade-offs (Decision 54).** "Asha moved to Sector 62" and "The office
    moved to Building 7" are not understood, though they can be real addresses. A
    capitalised thing at the start of a sentence ("Launch moved to Pune") still looks like
    a person.
13. **First person has no speaker.** Sources have no speaker field, so every "I" from
    every source is the same `user` entity.
14. **Entity resolution is exact** after normalisation, plus declared aliases. No fuzzy or
    semantic matching; accents are not folded ("Zürich" ≠ "Zurich").
15. **The question parser** handles one entity, one predicate (by keyword), one date and
    one scope per question. Known gaps:
    - "Where does Rita work?" maps to the team (`works_in`), not the employer.
    - "Where is Rita based?" reads home (`lives_in`) for a person (Decision 59). A
      person with only an office gets an abstention, not the office.
    - A history question with no subject abstains.
    - A question that matches only through a synonym abstains.
16. **The hashing embedder is lexical.** Predicate matching relies on a word guard plus a
    0.72 threshold; the weakest true variant measured scores 0.741.
17. **A reused source's own `timestamp` and `ref` columns hold the first message's
    values.** Nothing reads them any more; each message's time and ref are used and the
    ref is stored per evidence row (Decision 53).

Engineering:

18. **Not built for scale.** `decisions_for_claim` and the pooling eligibility check scan
    the decision log, alias lookup scans all entities, the graph is rebuilt in full on
    each `/graph` and `/claims/{id}` request, every ingest re-checks every dependency, and
    record-time queries run one revision query per claim. All fine at demo size. Only
    the search was bounded (Decision 60): it scores at most 50 claims, but still loads
    every believed claim to shortlist them.
19. **One process.** The write locks are in-process; several uvicorn workers would not
    share them. SQLite is single-writer anyway. The demo workspace is lost on restart.
20. **No authentication, no tenants, no schema migrations** (only the additive-column
    step for the v2 columns).
21. **Graph layout** gets crowded for an entity with many claims. The graph library loads
    from a CDN.
22. **No CI, no container file.** The repository is on GitHub; nothing runs there.
23. **Two V2 audit findings are open.** A question with a past valid time and a later
    record cutoff can show a staleness warning from after that valid time (the read-time
    re-check runs only without a record cutoff). The LLM adapter treats any non-empty
    model reply as covering the whole text, so a missed fact is reported as complete.

## Next steps, in priority order

### Before submission (8 December 2026, 23:59 IST)

1. Done: `memorymesh-v2` merged into `main` and pushed.
2. **Fix limitation 23** if time allows, one commit per finding, the same way as the
   other audit fixes.
3. **Record the demo video** with `docs/DEMO_SCRIPT.md` (ten scenes, under five minutes).
4. **Read the code you will be asked about** (`docs/INTERVIEW_QA.md` points to it):
   `engine/rules.py`, `engine/temporal.py`, `engine/confidence.py`, `engine/pipeline.py`
   (`_apply`, `_pooled_support`, `_auto_resolve`), `retrieval/query.py` (`ask`,
   `_relevance`), `extraction/rule_based.py` (`_read_clause`, the checks).

### Highest value next

5. **Run the LLM extractor for real and measure it** on the decision benchmark and on a
   new held-out set written by someone else. Set `MEMORYMESH_EXTRACTOR`,
   `MEMORYMESH_LLM_MODEL` and a key, run `python -m eval.run --env-extractor`, and check
   that calls succeeded (it falls back to the rule-based extractor). Report only measured
   numbers. This is the most direct fix for limitation 10.
6. **A third held-out set, written by someone other than the owner or the rule author**,
   run once.
7. **MCP server** around `memorymesh/agent/tools.py`. Needs the `mcp` package (a new
   dependency; ask first).
8. **Negations as stored negative claims** (limitation 7), reconciled by the rules so that
   order independence holds for them too.
9. **A speaker field on sources** (limitation 13).

### After that

10. **Postgres and pgvector**, Alembic migrations, indexes replacing the scans in
    limitation 18; swap `HashingEmbedder` for real embeddings and re-measure 0.72 and the
    relevance floor.
11. **Learned source reliability and multi-agent trust.**
12. **Consolidation** of long supersession chains without breaking record-time queries.
13. **Scope hierarchy**, per-window stored staleness, a scheduler for future-dated changes.
14. **UI**: a layout that separates each entity's claims, browser tests.
15. **Operations**: authentication, Dockerfile, CI running `pytest` and the benchmarks.
