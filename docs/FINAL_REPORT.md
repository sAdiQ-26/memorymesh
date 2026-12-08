# Final report: what changed and why

SpectoV National Hackathon '26, AI track, SNH-AI-03 (conflict-aware long-term AI memory).
Written on 7 December 2026 for the submission on 8 December 2026, on branch `main`. The v2
sprint ended at `b962803`; the fixes from the second internal review (next section) end
at `e58218c`.

## Summary

- An internal review of the submitted version, commit `2744f56` (done with Codex), found
  that the engine is correct internally, but ordinary language often does not reach the
  right memory slot, some input is silently lost, and retrieval answers questions it
  should abstain on.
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
- **A second internal review** of the v2 code (`ac2d34c`) found nine more issues. They
  were then fixed (next section).

## Fixes from the second internal review

The second internal review (7 December 2026) looked at `ac2d34c`. Its most serious
finding was a confident answer about the wrong subject. The nine fixes below come from
its findings, not from held-out data. Fixes 1 to 7 were the owner's first request; 8 and
9 were issues outside it, fixed when the owner asked. Each issue was reproduced first,
then fixed in its own commit, with tests. No held-out set was run, and the retrieval
test split was not re-run.

| # | Issue, as the review observed it | Fix | Commit | Tests |
|---|---|---|---|---:|
| 1 | With only Quartzbox in memory, "What Python version does Juniperbox run?" answered Quartzbox's 3.13 | A named subject that is not in memory gets "I have no memory about Juniperbox." Only a question with no subject searches every subject (Decision 55) | `7a20a3f` | 758 → 768 |
| 2 | "Show the history of Quartzbox in 2024" listed a version from 2026 | A history question with a date lists only claims valid then (Decision 56) | `587d3dd` | → 773 |
| 3 | Retrying a failed segment (staging scope, ref `doc7`, January 2024) stored a general claim with no ref, starting on the retry date | The failed segment's envelope is saved and restored on retry: scope, event time and end, message time and ref, conditions. The caller can override scope and record time (Decision 57) | `5e0dfb2` | → 779 |
| 4 | On a resumed timeline, the copied evidence lost its ref (`release/7`) and extraction method; the pooled copy too | One helper, `copy_evidence`, copies every evidence column (Decision 58) | `e59eec4` | → 781 |
| 5 | "Rita is based in Delhi" stored a home, but "Where is Rita based?" found nothing | For a person, a "based" question reads `lives_in`; "office" keeps `office_location` (ADR 0007, Decision 59) | `b726f6d` | → 786 |
| 6 | A search took 106.66 ms at 250 claims (measured at `b726f6d`, just before the fix) | Word vectors cached per embedder; at most 50 claims scored, picked by a trigram shortlist with a ranking tie-break; each word pair compared once per search. The 0.65 floor is unchanged (Decision 60) | `520e015` | → 796 |
| 7 | Out-of-order replay: Vega 3.10 and 3.12 both "active" on 1 April | A record-time query uses the last revision written, not the latest supplied record time (Decision 61) | `afcdbb5` | → 800 |
| 8 | The library in March, asked with a July record cutoff, was "stale because the current value is 3.12" | With a cutoff, conditions are still re-checked at the time asked about, using only conditions and base claims known by the cutoff (Decision 62) | `4a44535` | → 807 |
| 9 | A model reply that covered "Tern uses Python 3.12." but not "Ada lives in Bern" was one understood segment, "complete" | Model claims are assigned to clauses; a clause with none falls back to the rules or is reported as not understood (Decision 63) | `e58218c` | → 812 |

**Numbers after the fixes** (7 December 2026, at `e58218c`):

| Measure | Command | Before (`ac2d34c`) | After (`e58218c`) |
|---|---|---:|---:|
| Tests | `.venv/bin/python -m pytest -q` | 758 passed | 812 passed |
| Demo checks | `.venv/bin/python -m memorymesh.demo` | 33 / 33 | 33 / 33 |
| Decision benchmark | `.venv/bin/python -m eval.run` | core 59/60, paraphrase 15/26 | unchanged |
| Extraction development set | `.venv/bin/python -m eval.extraction` | 76 / 76 | 76 / 76 |
| Retrieval, validation | `.venv/bin/python -m eval.questions` | 33 / 33 | 33 / 33 |

**Search latency** (`.venv/bin/python -m eval.latency`: one TestClient,
in-memory SQLite, one version claim per entity, a fresh database per size, median of 7
requests after 1 warm-up, same machine; "Before" measured at `b726f6d`, just before fix 6;
"after" at `e58218c`):

| Route | 25 claims | 100 claims | 250 claims |
|---|---:|---:|---:|
| Search "lavender sunset", before | 11.40 ms | 42.76 ms | 106.66 ms |
| Search "lavender sunset", after | 3.37 ms | 6.13 ms | 9.09 ms |
| Named lookup, after | 1.55 ms | 1.72 ms | 2.24 ms |
| Whole graph, after (not changed) | 1.82 ms | 3.71 ms | 7.70 ms |

The search abstains in every row, as it should. On a scratch memory of 276 claims, 112
searches gave the same answers with the 50-claim cap as without it. Without the
tie-break, 5 of them changed.

**Where a fix differs from the request, and other trade-offs:**
- **Fix 3 does not restore the original record time.** An existing test pins that a
  retried claim is recorded when the system actually learned it, so record-time queries
  stay truthful. The original record time is kept in the envelope and in the decision's
  reason, and the caller can pass `recorded_at` to override.
- **Fix 1:** a first-person question with no `user` in memory abstains ("I have no memory
  about you."). A stored value also counts as known, so "Anything about Delhi?" still
  searches.
- **Fix 5:** "Where is Kim based?" for a person with only an office abstains. There is no
  fallback to the other slot.
- **Fix 6:** the shortlist is lexical. With real embeddings, a claim related only in
  meaning could be left out when there are more than 50 candidates.
- **Fix 7:** revisions are cumulative snapshots, so a backdated write's revision can carry
  a window end learned after the cutoff. Imports in record order avoid it.
- **Mutation checks:** each new piece was switched off in turn and the full suite run.
  Every piece that changes behaviour made at least one test fail. The word-pair memo and
  the shared default embedder only change speed, so only the latency numbers cover them.

- **Fix 8:** a question with a record time but no valid time keeps the flag as it was
  recorded then.
- **Fix 9:** coverage is per clause, so a clause with two facts counts as covered if the
  model returned one of them. It is tested with scripted model replies only; the live
  model path has still never run.

## 1. Starting point

The first internal review (done with Codex) looked at the submitted version, `2744f56`.
Before any change, the baseline was reproduced exactly at `2744f56`:
- `pytest -q`: 453 passed.
- `python -m memorymesh.demo`: 33 of 33 checks.
- `python -m eval.run`: core 60/60, paraphrase 13/26.

## 2. What was found and what was done

Each defect was reproduced with a probe on an in-memory database before it was fixed.

| Defect (at `2744f56`) | Fix | Commit | Status now |
|---|---|---|---|
| `POST /demo/run` wiped the real database | Demo runs in its own in-memory workspace, chosen by a header (ADR 0003) | `21286d5` | Fixed |
| The demo clock applied to every client | The demo workspace has its own fixed clock; the real one is untouched | `21286d5` | Fixed |
| Silent partial loss: one sentence stored, the next left no trace | One outcome and one log row per segment; partial input reported; retry endpoint (ADR 0004) | `602055c` | Fixed |
| Residence, preference and employment wording not understood; "residence" could never supersede | New predicates (`lives_in`, `works_at`, `prefers` with a use) and paraphrase patterns | `af1725e` | Improved, not solved (held-out 9/30) |
| **Found:** "no longer uses 3.9" stored as an active 3.9 claim | Negation closes the matching claim (END) and is never stored (ADR 0005) | `af1725e` | Fixed |
| **Found:** "last month" dated at the record date | Relative dates resolved against the statement date | `af1725e` | Fixed |
| Hedging only lowered confidence; nothing marked a claim uncertain | `hedged` flag on evidence; outcome "disputed" | `af1725e` | Fixed |
| A hedged claim superseded a firm one | A hedge against a firmer claim is CONTRADICT, never SUPERSEDE (ADR 0009) | `af1725e` | Fixed |
| No abstention ("favourite opera", "version in 2024", World Cup) | Every constraint kept; abstain with a reason below a relevance floor (ADR 0010) | `0b74276` | Fixed |
| An embedder failure crashed search (HTTP 500) | Abstains with "Search is unavailable" | `0b74276` | Fixed |
| A three-way conflict left a retracted claim's conflict open | A retracted claim leaves every conflict | `de0ad21` | Fixed |
| A corroboration dropped the conditions it stated | Conditions kept on the corroborated claim | `75ea221` | Fixed |
| A past-date question showed today's staleness | Re-checked at the date asked about, read-only (ADR 0013) | `2825795` | Fixed |
| A reused source gave every message the first message's time | Each message keeps its own time and reference | `c63b085` | Fixed |
| Out-of-order import | Not reproduced in four variants at the time; the second review reproduced it (Vega case) | `afcdbb5` | Fixed by review fix 7, with a documented limit |

Fixes made after reading a held-out set are labelled **post-hoc**. Neither set was re-run
for an official number.

| Post-hoc fix | After | Commit |
|---|---|---|
| First person as `user`, subject and value checks, "never" as a negation, garbled team values | held-out v1 | `283716a` |
| Versions of any capitalised product, not three known ones (Decision 49) | held-out v2 | `69dde6e` |
| "favourite X is Y" is a preference with a use (Decision 50) | held-out v2 | `bb441c0` |
| A home or office must be a place with a fitting owner (Decision 54); also fixes two wrong writes from Decision 49 | found in a probe after held-out v2; not one of its items | `b962803` |

- The post-hoc code was developed on the developer's own cases, with different product
  names and sentences. No held-out sentence or product name is in the code or the tests.
- **First-person questions** ("Where do I live?" → the `user` entity) were added **after**
  the single run of the retrieval test set. That change applies only when a `user` entity
  exists. The test memory has none, so it cannot have changed the test result. The test
  set was not re-run.

## 3. Numbers

Each line comes from a command run on 7 December 2026.

| Measure | Command | Before (`2744f56`) | End of sprint (`b962803`) |
|---|---|---:|---:|
| Tests | `.venv/bin/python -m pytest -q` | 453 passed | 758 passed |
| Demo checks | `.venv/bin/python -m memorymesh.demo` | 33 / 33 | 33 / 33 |
| Decision benchmark, core | `.venv/bin/python -m eval.run` | 60 / 60 | 59 / 60 |
| Decision benchmark, paraphrase | same | 13 / 26 | 15 / 26 |
| Decision benchmark, all | same | 73 / 86 | 74 / 86 |
| Extraction development set | `.venv/bin/python -m eval.extraction` | did not exist | 76 / 76 |
| Retrieval, validation | `.venv/bin/python -m eval.questions` | 25 / 33 (8 wrong answers, at `283716a`) | 33 / 33 |
| Retrieval, test (run once, at `0b74276`) | `… eval.questions --split test` | not run | 33 / 33 |
| **Held-out v1** (run once, at `af1725e`) | `.venv/bin/python -m eval.heldout` | not run | **7 / 30** |
| **Held-out v2** (run once, at `07f67fd`) | `… eval.heldout eval/heldout_v2_sadiq.jsonl` | not run | **9 / 30** |

How to read these numbers:

- **Only the held-out sets are independent.** Each was written by the project owner, kept
  out of the repository, and run once. Neither was run on `2744f56`, so there is no
  independent number for the submitted version.
- **The held-out runs happened mid-sprint.** v1 ran after items 1–3. v2 ran after item 4,
  on code identical to `0b74276`. Later fixes have no held-out number.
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

## 4. Known limitations (the ones that matter most)

[`docs/LIMITATIONS.md`](LIMITATIONS.md) has the full list (23 items).

1. **Recall on unseen wording** is low (held-out 9/30). The LLM extractor that could
   address it has never been run or measured.
2. **A negation that arrives before its fact** has nothing to close, so the later fact is
   believed. Order independence holds for positive claims only.
3. **Backdated imports** (a record time earlier than the last ingest) can clear stale
   flags, because dependencies are re-checked at that earlier time. A backdated write's
   revision can also carry a window end learned after the cutoff (Decision 61). Imports
   should be in record order.
4. **Thresholds are hand-picked**, including the relevance floor. The floor was tuned on
   33 validation questions, only 8 of which use the search path.
5. **First person has no speaker**: every "I" from every source is the same `user`.
6. **Place check trade-off**: "Asha moved to Sector 62" and "The office moved to
   Building 7" are not understood.
7. **Little scale work**: SQLite, one process, full scans for the graph, claim detail
   and decision log. Only the search cost was bounded (review fix 6).
8. **Not verified**: the LLM paths against real APIs, Postgres, Python 3.12/3.13, a clean
   install on another machine, the JavaScript.
9. **LLM coverage is per clause** (review fix 9): a clause with two facts counts as covered
   if the model returned one of them.

## 5. How the work was done

- **Rules followed:**
  - one commit per item;
  - the full suite and the demo green after every commit;
  - no test deleted, weakened or skipped;
  - no new dependency;
  - no paid API call;
  - nothing pushed or merged until the owner asked. `memorymesh-v2` was then
    fast-forwarded into `main` and pushed on the owner's instruction.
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
- **Mutation checks**: for item 5, the post-hoc fixes and the review fixes, each new piece
  was switched off in turn and the full suite run. Every piece that changes behaviour
  made at least one test fail (two speed-only pieces of review fix 6 are covered by the
  latency numbers instead). One piece that no test covered (the office-owner check) got
  a test before its commit.
- **One recorded mistake**: the message of commit `b962803` says "757 -> 758" tests. The
  right figure is 737 → 758. It was not amended at the time. On 8 December 2026 the
  history was rewritten once, at the owner's request, only to remove the Co-Authored-By
  lines from the commit messages. File contents, authors and dates did not change, and
  the commit IDs in these documents were updated to the new ones.

## 6. Reproduce

```bash
.venv/bin/python -m pytest -q
.venv/bin/python -m memorymesh.demo
.venv/bin/python -m eval.run
.venv/bin/python -m eval.extraction
.venv/bin/python -m eval.questions
.venv/bin/python -m eval.latency
```

The held-out item files are not in the repository. Their graded results are committed in
`eval/heldout_results.md` and `eval/heldout_v2_results.md`, and the v2 raw output in
`eval/heldout_v2_trace.txt`.

## 7. AI assistance

The v2 fixes and these documents were written with Claude Code (Claude Opus 5.5) under
the project owner's direction. The owner:
- approved each design decision (D1–D7, Decision 43, the post-hoc fixes, the nine
  review fixes);
- wrote both held-out sets;
- set the rules above.

The README's "How I built this" section covers the earlier phases. No LLM
produced any number in this report: each one comes from the code in this repository.
