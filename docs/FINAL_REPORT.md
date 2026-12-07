# MemoryMesh: final report on the v2 fixes

SpectoV National Hackathon '26, AI track, SNH-AI-03 (conflict-aware long-term AI memory).
Written on 7 December 2026 for the submission on 8 December 2026. Branch `memorymesh-v2`,
last engine commit `9c59647`.

## Summary

- An independent technical evaluation (done with Codex) scored the submitted version,
  commit `9a398f0`, at 70/100. Its main finding: the engine is correct internally, but
  ordinary language often does not reach the right memory slot, some input is silently
  lost, and retrieval answers questions it should abstain on.
- In a one-day sprint, every defect it reported, plus two found while reproducing them,
  was reproduced and then fixed with tests, or recorded as a known limit. Nothing was
  rebuilt.
- **Independent measures.** These are the only numbers not written by the rule author:
  two held-out sets written by the project owner, each run once. **v1: 7/30. v2: 9/30.**
  - v2 stored 0 false claims and gave 0 wrong answers.
  - v1 stored 6 false claims and gave 1 wrong answer.
  - The two sets contain different items, so this is not a controlled before/after
    comparison.
- **Main remaining weakness:** recall on unseen wording. The rule-based extractor misses
  most sentences that have no pattern. It now reports them as "not understood" instead of
  guessing.
- The LLM extractor exists behind an interface but has never been run against a real
  API, so it has no measured number.

## 1. Starting point

The evaluation scored `9a398f0` on six criteria:

| Criterion | Score |
|---|---:|
| Technical implementation | 19 / 25 |
| Innovation | 14 / 20 |
| Problem solving | 15 / 20 |
| User experience | 11 / 15 |
| Scalability | 5 / 10 |
| Presentation | 6 / 10 |
| **Total** | **70 / 100** |

Before any change, the baseline was reproduced exactly at `9a398f0`:
- `pytest -q`: 453 passed.
- `python -m memorymesh.demo`: 33 of 33 checks.
- `python -m eval.run`: core 60/60, paraphrase 13/26.

## 2. What was found and what was done

Each defect was reproduced with a probe on an in-memory database before it was fixed.

| Defect (at `9a398f0`) | Fix | Commit | Status now |
|---|---|---|---|
| `POST /demo/run` wiped the real database | Demo runs in its own in-memory workspace, chosen by a header (ADR 0003) | `030aed5` | Fixed |
| The demo clock applied to every client | The demo workspace has its own fixed clock; the real one is untouched | `030aed5` | Fixed |
| Silent partial loss: one sentence stored, the next left no trace | One outcome and one log row per segment; partial input reported; retry endpoint (ADR 0004) | `98830a4` | Fixed |
| Residence, preference and employment wording not understood; "residence" could never supersede | New predicates (`lives_in`, `works_at`, `prefers` with a use) and paraphrase patterns | `ced330b` | Improved, not solved (held-out 9/30) |
| **Found:** "no longer uses 3.9" stored as an active 3.9 claim | Negation closes the matching claim (END) and is never stored (ADR 0005) | `ced330b` | Fixed |
| **Found:** "last month" dated at the record date | Relative dates resolved against the statement date | `ced330b` | Fixed |
| Hedging only lowered confidence; nothing marked a claim uncertain | `hedged` flag on evidence; outcome "disputed" | `ced330b` | Fixed |
| A hedged claim superseded a firm one | A hedge against a firmer claim is CONTRADICT, never SUPERSEDE (ADR 0009) | `ced330b` | Fixed |
| No abstention ("favourite opera", "version in 2024", World Cup) | Every constraint kept; abstain with a reason below a relevance floor (ADR 0010) | `cc0d819` | Fixed |
| An embedder failure crashed search (HTTP 500) | Abstains with "Search is unavailable" | `cc0d819` | Fixed |
| A three-way conflict left a retracted claim's conflict open | A retracted claim leaves every conflict | `9c12f93` | Fixed |
| A corroboration dropped the conditions it stated | Conditions kept on the corroborated claim | `e106d12` | Fixed |
| A past-date question showed today's staleness | Re-checked at the date asked about, read-only (ADR 0013) | `cea4101` | Fixed |
| A reused source gave every message the first message's time | Each message keeps its own time and reference | `f82d79d` | Fixed |
| Out-of-order import | Not reproduced in four variants | — | Known limit (related effect below) |

Fixes made after reading a held-out set are labelled **post-hoc**. Neither set was re-run
for an official number.

| Post-hoc fix | After | Commit |
|---|---|---|
| First person as `user`, subject and value checks, "never" as a negation, garbled team values | held-out v1 | `bf9e9e3` |
| Versions of any capitalised product, not three known ones (Decision 49) | held-out v2 | `dd5e94e` |
| "favourite X is Y" is a preference with a use (Decision 50) | held-out v2 | `d5186ed` |
| A home or office must be a place with a fitting owner (Decision 54); also fixes two wrong writes from Decision 49 | found in a probe after held-out v2; not one of its items | `9c59647` |

- The post-hoc code was developed on the developer's own cases, with different product
  names and sentences. No held-out sentence or product name is in the code or the tests.
- **First-person questions** ("Where do I live?" → the `user` entity) were added **after**
  the single run of the retrieval test set. That change applies only when a `user` entity
  exists. The test memory has none, so it cannot have changed the test result. The test
  set was not re-run.

## 3. Numbers

Each line comes from a command run on 7 December 2026.

| Measure | Command | Before (`9a398f0`) | Now (`9c59647`) |
|---|---|---:|---:|
| Tests | `.venv/bin/python -m pytest -q` | 453 passed | 758 passed |
| Demo checks | `.venv/bin/python -m memorymesh.demo` | 33 / 33 | 33 / 33 |
| Decision benchmark, core | `.venv/bin/python -m eval.run` | 60 / 60 | 59 / 60 |
| Decision benchmark, paraphrase | same | 13 / 26 | 15 / 26 |
| Decision benchmark, all | same | 73 / 86 | 74 / 86 |
| Extraction development set | `.venv/bin/python -m eval.extraction` | did not exist | 76 / 76 |
| Retrieval, validation | `.venv/bin/python -m eval.questions` | 25 / 33 (8 wrong answers, at `bf9e9e3`) | 33 / 33 |
| Retrieval, test (run once, at `cc0d819`) | `… eval.questions --split test` | not run | 33 / 33 |
| **Held-out v1** (run once, at `ced330b`) | `.venv/bin/python -m eval.heldout` | not run | **7 / 30** |
| **Held-out v2** (run once, at `e962e50`) | `… eval.heldout eval/heldout_v2_sadiq.jsonl` | not run | **9 / 30** |

How to read these numbers:

- **Only the held-out sets are independent.** Each was written by the project owner, kept
  out of the repository, and run once. Neither was run on `9a398f0`, so there is no
  independent number for the evaluated version.
- **The held-out runs happened mid-sprint.** v1 ran after items 1–3. v2 ran after item 4,
  on code identical to `cc0d819`. Later fixes have no independent score.
- **Core 59/60 is a deliberate change of meaning.** Under decision D5, "Hank is based in
  Paris" is now Hank's home, not his office (ADR 0007). The label was not edited.
- **The extraction development set and both retrieval sets were written by the same
  author as the code.** They show that the designed shapes work. They are not accuracy
  estimates. Only 8 retrieval validation questions use the search path that the
  relevance floor controls.
- **86 statements and 30 held-out items are small.** One case moves a percentage a lot.

### Held-out results by group

| Group | Items | v1 PASS | v2 PASS | v2 vacuous | v2 partial | v2 FAIL |
|---|---:|---:|---:|---:|---:|---:|
| residence | 4 | 1 | 1 | 0 | 0 | 3 |
| employment | 4 | 1 | 1 | 0 | 1 | 2 |
| preference | 2 | 0 | 0 | 0 | 1 | 1 |
| preference_context | 2 | 0 | 0 | 0 | 0 | 2 |
| software_version | 3 | 0 | 0 | 0 | 0 | 3 |
| hedged | 3 | 0 | 0 | 0 | 2 | 1 |
| negation | 3 | 1 | 2 | 0 | 0 | 1 |
| multi_fact | 3 | 1 | 1 | 0 | 1 | 1 |
| irrelevant_query | 3 | 0 | 1 | 2 | 0 | 0 |
| unsupported | 3 | 3 | 3 | 0 | 0 | 0 |
| **all** | **30** | **7** | **9** | **2** | **5** | **14** |
| stored something false | | 5 items (6 claims) | 0 | | | |
| answered wrongly | | 1 | 0 | | | |

Causes of the v2 failures, most items first (`eval/heldout_v2_results.md`):
1. **Only three products were known.** This affected 6 items and the setups of 2 more.
   It was fixed post-hoc (Decision 49).
2. **Unseen wording.** Examples: "renting a flat in", "is settled in", "has been with",
   "started a new job at … two weeks ago". This is a known limit.
3. **A leading phrase before the subject** ("On Fridays I", "Someone told me Meera").
   The clause is reported as not understood: safe, but the fact is lost.
4. **"favourite X is Y"** was stored as its own attribute. Fixed post-hoc (Decision 50).

## 4. Provisional self-assessment

This is **not a measurement**. It was written by the developer and the AI assistant who
made the changes, so it may lean high. The official score is still the evaluation's
70/100 for `9a398f0`. The current code has not been scored independently.

| Criterion | Evaluated | Provisional | Reason |
|---|---:|---:|---|
| Technical implementation | 19 / 25 | 21 / 25 | Every reported engine and API defect was reproduced and fixed with tests (453 → 758). The extractor is still pattern-based, and the LLM path has never run |
| Innovation | 14 / 20 | 14 / 20 | The sprint fixed correctness. "Never" handling, hedges as disputes and past-date staleness are refinements, not new ideas |
| Problem solving | 15 / 20 | 16 / 20 | Silent loss, wrong negations and false answers are fixed, and v2 wrote nothing false. But the main finding, ordinary language reaching the slot, is only partly fixed (9/30) |
| User experience | 11 / 15 | 12 / 15 | Safe demo with a workspace badge and Exit demo, an outcome per sentence with retry, abstention reasons. The JavaScript has no automated tests |
| Scalability | 5 / 10 | 5 / 10 | Nothing was done for scale. The locks are per workspace and in one process. The scans listed in HANDOFF remain |
| Presentation | 6 / 10 | 7 / 10 | Docs match the code, with ADRs, a demo script and every number tied to a command. The headline independent numbers are low |
| **Total** | **70** | **about 75** (range 72–78) | |

## 5. Known limitations (the ones that matter most)

`HANDOFF.md` has the full list (22 items).

1. **Recall on unseen wording** is low (held-out 9/30). The LLM extractor that could
   address it has never been run or measured.
2. **A negation that arrives before its fact** has nothing to close, so the later fact is
   believed. Order independence holds for positive claims only.
3. **Ingesting with an earlier record time than the last ingest can clear stale flags**,
   because dependencies are re-checked at that earlier time.
4. **Thresholds are hand-picked**, including the relevance floor. The floor was tuned on
   33 validation questions, only 8 of which use the search path.
5. **First person has no speaker**: every "I" from every source is the same `user`.
6. **Place check trade-off**: "Asha moved to Sector 62" and "The office moved to
   Building 7" are not understood.
7. **No scale work**: SQLite, one process, full scans.
8. **Not verified**: the LLM paths against real APIs, Postgres, Python 3.12/3.13, a clean
   install on another machine, the JavaScript.

## 6. How the work was done

- **Rules followed:**
  - one commit per item;
  - the full suite and the demo green after every commit;
  - no test deleted, weakened or skipped;
  - no new dependency;
  - no paid API call;
  - nothing pushed, `main` untouched.
- **Tests whose expectation changed**, each replaced with a documented correct
  expectation:
  - "Alice is based in Munich" (office) became an explicit office sentence, after D5
    made "based in" mean home for a person. The demo scenario and its end-to-end test
    changed with it.
  - The demo API tests now check that real data survives `/demo/run` and `/demo/reset`,
    instead of checking that the reset emptied everything (D1).
  - The rule-order test expects 14 rules (END and the hedge rule were added).
  - "favourite colour" was the example of an unknown attribute. It is now "car colour",
    because a favourite became a preference (Decision 50).
  - The pinned benchmark numbers in `tests/test_eval.py` follow the re-run results above.
- **Mutation checks**: for item 5 and the post-hoc fixes, each new piece was switched off
  in turn and the full suite run. Every piece made at least one test fail. One piece that
  no test covered (the office-owner check) got a test before its commit.
- **One recorded mistake**: the message of commit `9c59647` says "757 -> 758" tests. The
  right figure is 737 → 758. It was not amended, so history is not rewritten.

## 7. Reproduce

```bash
.venv/bin/python -m pytest -q
.venv/bin/python -m memorymesh.demo
.venv/bin/python -m eval.run
.venv/bin/python -m eval.extraction
.venv/bin/python -m eval.questions
```

The held-out item files are not in the repository. Their graded results are committed in
`eval/heldout_results.md` and `eval/heldout_v2_results.md`, and the v2 raw output in
`eval/heldout_v2_trace.txt`.

## 8. AI assistance

The v2 fixes and these documents were written with Claude Code (Claude Opus 5.5) under
the project owner's direction. The owner:
- approved each design decision (D1–D7, Decision 43, the post-hoc fixes);
- wrote both held-out sets;
- set the rules above.

The README's "Tools and third-party technology" section covers the earlier phases. No LLM
produced any number in this report: each one comes from the code in this repository.
