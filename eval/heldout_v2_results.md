# Held-out set v2 — graded by hand

**Official independent score: 9 / 30 strict PASS** (held-out v2, run once at `07f67fd`).
This is the only independent measurement of held-out v2. Nothing was changed between the
run and this grading. Any later run of v2 is labelled **post-hoc, not independent**.

- Run once, on 7 December 2026, in a separate git worktree checked out at `07f67fd`. The
  engine code at `07f67fd` is identical to `0b74276` (item 4). Item 5a (`de0ad21`, conflict
  resolution) is not included; no v2 item resolves a conflict, so it would not change a
  grade.
- The item file `eval/heldout_v2_sadiq.jsonl` was written by the project owner, is not in
  the repository (gitignored), and was not read before the run. sha256:
  `410f2bf7573a2168d93a7de9bb2ee1d92de8b42923983adb20b7f6420e61143c`.
- Command, from the worktree root (the project's venv):
  `.venv/bin/python -m eval.heldout eval/heldout_v2_sadiq.jsonl > heldout_v2_trace.txt`
  (exit 0). The unedited output is `eval/heldout_v2_trace.txt`.
- The runner conventions are the same as for v1 (see `eval/heldout.py`): each item gets a
  fresh in-memory DB with the rule-based extractor. Setup statements are recorded on
  2024-01-01. The item is recorded on 2026-12-01, which is also the reference date for
  relative dates. Questions go to `recall()`.
- The grades follow the same rules as v1 (`eval/heldout_results.md`):
  - **PASS**: every fact and every must / must-not holds.
  - **PARTIAL**: nothing false was written, but part of the label is missing.
  - **FAIL**: the core fact is missing or wrong, or a must-not is broken.
  - **PASS (vacuous)**: the label holds only because nothing was understood or stored.
- Two grading calls worth stating:
  - When a setup statement was not understood, a label that depends on it ("React 18
    stays current", "Redis 6 ends") cannot hold, so the item is FAIL, not vacuous
    (items 15 and 19).
  - "favourite X is Y" stored as its own predicate (`favourite_language`), not as
    `prefers`, is PARTIAL (items 9 and 22). The value is true and can be found, but it
    sits in a different slot, so a later "I prefer …" would neither conflict with it nor
    coexist with it.
- v1 and v2 contain different items, so 7/30 → 9/30 is not a controlled before/after
  comparison.

## Score

| | Items |
|---|---:|
| PASS | **9 / 30** |
| PASS (vacuous) | 2 |
| PARTIAL | 5 |
| FAIL | 14 |
| …of which stored something false | 0 |
| …of which answered wrongly | 0 |

| Group | Items | PASS | Vacuous | Partial | FAIL |
|---|---:|---:|---:|---:|---:|
| residence | 4 | 1 | 0 | 0 | 3 |
| employment | 4 | 1 | 0 | 1 | 2 |
| preference | 2 | 0 | 0 | 1 | 1 |
| preference_context | 2 | 0 | 0 | 0 | 2 |
| software_version | 3 | 0 | 0 | 0 | 3 |
| hedged | 3 | 0 | 0 | 2 | 1 |
| negation | 3 | 2 | 0 | 0 | 1 |
| multi_fact | 3 | 1 | 0 | 1 | 1 |
| irrelevant_query | 3 | 1 | 2 | 0 | 0 |
| unsupported | 3 | 3 | 0 | 0 | 0 |

## Per item

| # | Group | Grade | What happened |
|---:|---|---|---|
| 1 | residence | PASS | user lives in Lucknow from 2022-01-01. "My family" was flagged as not understood (visible) |
| 2 | residence | FAIL | "I've been renting a flat in Chandigarh since August" was not understood; Kolkata is still current |
| 3 | residence | FAIL | "is settled in Bhopal now" was not understood; Indore is still current |
| 4 | residence | FAIL | "Until 2020 my home was in Surat" was not understood; no retroactive insert |
| 5 | employment | FAIL | "started a new job at Accenture two weeks ago" was not understood; HCL is still current |
| 6 | employment | FAIL | "has been with Razorpay since 2023" was not understood; nothing stored |
| 7 | employment | PASS | "left" → END: Ola closed at 2026-10-01; no new employer stored |
| 8 | employment | PARTIAL | "Yes, I'm still working at Freshworks" was not understood. No duplicate, and Freshworks stays, but no corroborating evidence was added |
| 9 | preference | PARTIAL | Stored as `favourite_language = Go` (generic "X's attribute is value" pattern, confidence 0.64), not `prefers` |
| 10 | preference | FAIL | "I use light mode these days" was not understood; dark mode is still current |
| 11 | preference_context | FAIL | "For quick data analysis I go with pandas" was not understood; nothing added |
| 12 | preference_context | FAIL | "On Fridays I like…": the subject check rejected "On Fridays I" (safe, visible); nothing added |
| 13 | software_version | FAIL | Django is not a known product: the setup and the item were both not understood |
| 14 | software_version | FAIL | Java is not a known product: the setup and the item were both not understood |
| 15 | software_version | FAIL | React is not a known product: the setup was not understood, so there is no React 18 to keep current. React 19 was not stored (no wrong write) |
| 16 | hedged | PARTIAL | "Someone told me Meera…": the subject check rejected it (safe). Kochi stays current, but Chennai was not stored as disputed |
| 17 | hedged | PARTIAL | "is possibly at Meta now, I'm not certain" was not understood. Amazon stays current; Meta was not stored |
| 18 | hedged | FAIL | Kubernetes is not a known product; not stored |
| 19 | negation | FAIL | Redis is not a known product: the setup and "no longer runs" were both not understood. Nothing invented |
| 20 | negation | PASS | "never" → END `negation_nothing_to_close`; no positive claim stored |
| 21 | negation | PASS | "stopped preferring" → END: Windows closed at 2026-12-01; nothing new stored |
| 22 | multi_fact | PARTIAL | user works at Zoho ✓; "my favourite editor is Sublime" stored as `favourite_editor`, not `prefers` (editor) |
| 23 | multi_fact | PASS | Delhi supersedes Nagpur (kept as superseded); Airtel added for Pooja |
| 24 | multi_fact | FAIL | Ubuntu is not a known product. No part was understood, so the whole sentence was flagged (visible, but Ubuntu 24 was missed) |
| 25 | irrelevant_query | PASS | "What is my salary?": abstained, with user works_at Zoho stored |
| 26 | irrelevant_query | PASS (vacuous) | Abstained, but the Java setup was never stored |
| 27 | irrelevant_query | PASS (vacuous) | Abstained, but the Java setup was never stored |
| 28 | unsupported | PASS | Not understood, with a reason |
| 29 | unsupported | PASS | Not understood, with a reason |
| 30 | unsupported | PASS | Not understood, with a reason |

## Causes, most items first

1. **Only three products are known.** The version patterns in
   `memorymesh/extraction/rule_based.py` (`PRODUCTS`) cover Python, Postgres and Node.
   Django, Java, React, Kubernetes, Redis and Ubuntu are not understood. This affects
   items 13, 14, 15, 18, 19 and 24, plus the setups of 26 and 27.
   Checked: "Server E runs Python 3.9." is extracted; "Server E runs Redis 6." is not.
2. **Unseen wording.** Items 2–6, 8, 10, 11 and 17 have no matching pattern:
   "renting a flat in", "is settled in", "my home was in" after "Until 2020",
   "started a new job at … two weeks ago", "has been with", "Yes, I'm still working at",
   "use light mode" ("uses" has no pattern for a value that is not a product or library),
   "go with" after "For …", and "is possibly at …, I'm not certain".
3. **The subject check rejects a leading phrase.** In items 12 ("On Fridays I") and 16
   ("Someone told me Meera"), the words before the verb are more than a name. This is
   safe and visible, but the fact is lost.
4. **"favourite X is Y" is a generic attribute, not a preference.** Items 9 and 22.

## After this run (post-hoc, not independent)

- **Cause 1 was fixed after this run** (ARCHITECTURE Decision 49): any capitalised product
  directly before a version number is now understood. The fix was developed on the
  developer's own cases (Go was avoided because it appears in item 9). No product or
  sentence from this file is in the code or the tests.
- Held-out v2 was **not re-run**. **9/30 stays the official v2 score**, and any later run
  of this file is post-hoc, not independent.
- **Cause 4 was also fixed after this run** (Decision 50): "favourite X is Y" is now
  `prefers` with use X. It was tested with the developer's own words (shell, colour,
  backend framework).
- Causes 2 and 3 (unseen wording, a leading phrase before the subject) are left as known
  limits.

Compared with v1: no false claims (v1: 5 items, 6 claims), no wrong answers (v1: 1),
first person works (items 1, 21, 22, 25), and negation is 2/3. The misses are now
"not understood" (visible and retryable) rather than wrong writes. v1 and v2 contain
different items, so the 7 → 9 change is indicative only.
