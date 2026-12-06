# Held-out set v1 — graded by hand

**Official independent score: 7 / 30 strict PASS** (held-out v1, run once at `ced330b`).
This is the only independent measurement of held-out v1. The fixes that came after it
(first-person subject, subject guard, "never" as negation, garbled team values) were
written after reading this file, so any later run of v1 is labelled
**post-hoc, not independent**, and does not replace this score.

- Run once, on 7 December 2026, at commit `ced330b`. The engine code was identical to
  that commit.
- The item file `eval/heldout_sadiq.jsonl` is not in the repository (gitignored); the
  runner `eval/heldout.py` expects it next to itself.
- Command: `.venv/bin/python -m eval.heldout > heldout_trace.txt`
- Conventions, fixed before the run (see `eval/heldout.py`):
  - each item gets a fresh in-memory DB with the rule-based extractor;
  - setup statements are recorded on 2024-01-01;
  - the item is recorded on 2026-12-01, which is also the reference date for relative
    dates;
  - questions go to `recall()`.
- The labels are plain-English descriptions, so each item was graded by hand against its
  label:
  - **PASS**: every fact and every must / must-not holds.
  - **PARTIAL**: safe, but part of the label is missing.
  - **FAIL**: the core fact is missing or wrong, or a must-not is broken.
  - **PASS (vacuous)**: the label holds only because nothing was understood or stored.
- No rule was changed before this run was graded. Any rule written later was written after
  seeing this file, so a re-run would no longer be an independent measure.

## Score

| | Items |
|---|---:|
| PASS | **7 / 30** |
| PASS (vacuous) | 3 |
| PARTIAL | 2 |
| FAIL | 18 |
| …of which stored something false | 5 items (6 claims) |
| …of which answered wrongly | 1 |

| Group | Items | PASS | Vacuous | Partial | FAIL |
|---|---:|---:|---:|---:|---:|
| residence | 4 | 1 | 0 | 0 | 3 |
| employment | 4 | 1 | 0 | 0 | 3 |
| preference | 2 | 0 | 0 | 0 | 2 |
| preference_context | 2 | 0 | 0 | 0 | 2 |
| software_version | 3 | 0 | 1 | 0 | 2 |
| hedged | 3 | 0 | 0 | 2 | 1 |
| negation | 3 | 1 | 0 | 0 | 2 |
| multi_fact | 3 | 1 | 0 | 0 | 2 |
| irrelevant_query | 3 | 0 | 2 | 0 | 1 |
| unsupported | 3 | 3 | 0 | 0 | 0 |

## Per item

| # | Group | Grade | What happened |
|---:|---|---|---|
| 1 | residence | FAIL | "I shifted…": subject "I" is flagged ambiguous; nothing stored (visible, retryable) |
| 2 | residence | FAIL | The first-person setup and the item were both not understood |
| 3 | residence | PASS | Hyderabad from 2025-03-01; Mumbai closed at 2025-03-01 and kept as superseded |
| 4 | residence | FAIL | **Wrong write:** subject "Back in 2019 I", window [unknown, 2026-12-01) |
| 5 | employment | FAIL | **Wrong write:** subject "Got an offer from TCS and", value "them" |
| 6 | employment | FAIL | "I was at Wipro from 2021 till 2023" was not understood |
| 7 | employment | PASS | "quit" → END: Zomato closed at 2026-11-24 ("last week"); no new employer stored |
| 8 | employment | FAIL | The first-person setup and "Still at Flipkart…" were both not understood |
| 9 | preference | FAIL | **Wrong write:** subject "I really", value "coding in Rust" |
| 10 | preference | FAIL | Not understood |
| 11 | preference_context | FAIL | Not understood (first-person setup and item) |
| 12 | preference_context | FAIL | Not understood |
| 13 | software_version | FAIL | "bumped … up to" not understood; 3.10 stays current |
| 14 | software_version | FAIL | "has been on Node 20 since January" not understood |
| 15 | software_version | PASS (vacuous) | Planned change not understood, so 14 stays current and nothing was superseded |
| 16 | hedged | PARTIAL | The trailing "not sure" broke the pattern; Delhi stays current, but Pune was not stored as disputed |
| 17 | hedged | PARTIAL | "might be at Microsoft" not understood; Google stays current, Microsoft not stored |
| 18 | hedged | FAIL | "the server … Ubuntu 22": unknown subject and product; not stored |
| 19 | negation | PASS | END: 3.10 closed at 2026-12-01; no new version invented |
| 20 | negation | FAIL | **Wrong write, breaks the must-not:** "I have never lived in Chennai" stored as a positive `lives_in = Chennai` claim (subject "I have never"); "never" is not read as a negation |
| 21 | negation | FAIL | First person; not understood (the setup was not stored either) |
| 22 | multi_fact | FAIL | **Wrong writes:** Noida and Paytm attached to subjects "I'm Aman, I" and "I'm Aman, I I" |
| 23 | multi_fact | PASS | Node 16 → 20 superseded on Server B; Server C 3.11 added |
| 24 | multi_fact | FAIL | The whole three-part sentence was not understood (visible, but both facts were missed) |
| 25 | irrelevant_query | PASS (vacuous) | Abstained, but only because the first-person setup was never stored |
| 26 | irrelevant_query | FAIL | **Wrong answer:** "Which database does Server A use?" answered with Python 3.12 (item 4's job) |
| 27 | irrelevant_query | PASS (vacuous) | Abstained, but only because the setup was never stored |
| 28 | unsupported | PASS | Not understood, with a reason; not reported as success |
| 29 | unsupported | PASS | Not understood, with a reason |
| 30 | unsupported | PASS | Not understood, with a reason |

## Causes, most items first

1. **First person.** 15 of 30 items (1, 2, 4, 5, 6, 8–12, 20–22, 25, 27) have the user as subject ("I …"). The rule-based
   extractor has no "user" entity: a bare "I" is flagged ambiguous (safe), but an "I" after
   other words passes through.
2. **Subject check too weak (wrong writes).** Only a subject that is exactly a pronoun is
   caught. "Back in 2019 I", "I really", "I have never", "I'm Aman, I", and "Got an offer
   from TCS and" are accepted as entity names. These are 5 of the 6 false facts.
3. **"never" is not a negation marker.** Item 20 stores the opposite of what was said.
4. **Unseen wording.** "bumped up to", "has been on … since", "might be at", a trailing
   "not sure", and planned changes.
5. **Retrieval does not abstain.** Item 26 (planned for item 4).
