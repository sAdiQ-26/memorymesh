# Decision benchmark

A labelled set of statement sequences, each with the decision a correct memory should
take for every statement. The runner replays them on a fresh in-memory database with the
rule-based extractor and a fixed clock, then reports precision and recall per action.

```bash
.venv/bin/python -m eval.run          # markdown report
.venv/bin/python -m eval.run --json   # every outcome, machine-readable
```

No API key and no network. `tests/test_eval.py` checks the scoring arithmetic and that
the numbers below still hold.

## What is in it

`cases.yaml` has 42 sequences and 86 statements, in two splits:

- **core** (27 sequences, 60 statements): sentence shapes the rule-based extractor is
  designed to read. Every one of the eight actions is labelled at least twice. It covers
  supersession, retroactive inserts before and inside a window, corroboration from
  several sources, less specific restatements, refinement of versions and org paths,
  multi-valued and scoped coexistence, timeless and same-period contradictions,
  rejection (hearsay, impossible windows, before the entity existed), pooled weak support,
  and moving a start date backwards.
- **paraphrase** (15 sequences, 26 statements): the same kinds of facts in natural wording
  outside those shapes ("We upgraded Server Q to Python 3.12", "Mia is fluent in Spanish",
  negation plus coreference, an entity named without its alias).

Labels were written by hand before the runner was first run, following the behaviour
defined in `ARCHITECTURE.md`. A statement that produces no claim counts as `UNPARSED`.

## Results

Measured on 7 December 2026 with the rule-based extractor, after v2 item 3 (paraphrase
extraction, negation as END, hedged statements disputed) and its follow-up (first person,
subject and value checks, "never" as negation). Before item 3 (commit `98830a4`) the
numbers were core 60/60, paraphrase 13/26, all 73/86, 10 UNPARSED. Item 3 itself
(`ced330b`) gave the same correct counts as below with 7 UNPARSED and one wrong write;
the follow-up turned that wrong write into an UNPARSED.

| Split | Sequences | Statements | Correct | Accuracy |
|---|---:|---:|---:|---:|
| core | 27 | 60 | 59 | 0.98 |
| paraphrase | 15 | 26 | 15 | 0.58 |
| all | 42 | 86 | 74 | 0.86 |

Per action, all statements:

| Action | Labelled | Predicted | Correct | Precision | Recall |
|---|---:|---:|---:|---:|---:|
| ADD | 41 | 40 | 37 | 0.93 | 0.90 |
| COEXIST | 6 | 5 | 5 | 1.00 | 0.83 |
| CONTRADICT | 4 | 4 | 4 | 1.00 | 1.00 |
| CORROBORATE | 11 | 9 | 9 | 1.00 | 0.82 |
| END | 0 | 1 | 0 | 0.00 | n/a |
| REFINE | 3 | 2 | 2 | 1.00 | 0.67 |
| REJECT | 6 | 6 | 6 | 1.00 | 1.00 |
| RETROACTIVE_INSERT | 2 | 2 | 2 | 1.00 | 1.00 |
| SUPERSEDE | 13 | 9 | 9 | 1.00 | 0.69 |
| UNPARSED | 0 | 8 | 0 | 0.00 | n/a |

The full per-split tables and the list of the 12 mismatches are printed by the runner.
The runner scores the first decision of each statement.

## How to read these numbers

- **Core is a coverage and regression check, not an accuracy estimate.** The same
  author wrote the rules and the labels, so the core split mostly confirms that the
  documented behaviour is implemented. It does catch regressions: change a rule and a
  label will fail.
- **The one core mismatch is a deliberate change of meaning, not a bug fix in
  disguise.** v2 decision D5: for a person, "based in" means where they live
  (`lives_in`), and "office" is kept for offices. "Hank is based in Paris." is labelled
  CORROBORATE of Hank's Paris office and is now a new `lives_in` claim (ADD). The label
  was not edited.
- **Paraphrase 15/26 is where the system still breaks.** Item 3 fixed two statements
  ("We upgraded Server Q to Python 3.12 on June 1 2025", "Kim has relocated to our Munich
  office"). The paraphrase split was visible while item 3 was developed (it was listed in
  the v2 plan), so it is not a clean held-out measure; the extraction rules were written
  against `eval/extraction_dev.yaml` instead, and the independent check is the held-out
  set run once (see the v2 report).
- Eight statements produce no claim ("Server P is on Python 3.10 these days",
  "Python 3.11 is what Server S runs", "Mia is fluent in Spanish", "Server U: Python
  3.12.", "has been running ... since", "switched over to", "is working from the Seville
  office now", and the Leo statement below).
- **"Leo is now part of the Platform team within Engineering."** (labelled REFINE). Item
  3 read it as the malformed team value "Platform team within Engineering", which
  superseded Leo's Engineering claim: a wrong write. The follow-up rejects a team value
  that still has a unit word or "within" inside it, so the statement is now reported as
  not understood. It is still a miss, but nothing false is stored. No pattern was added
  to make it pass.
- "Server R no longer uses Python 3.9; it now runs 3.11." is scored END (first decision)
  against a SUPERSEDE label. The statement now gives two decisions, END on 3.9 and ADD of
  3.11 from the same date, so the final timeline is the labelled one; only the first
  action differs.
- Two wrong ADDs are entity-resolution errors, unchanged by item 3: "The ledger
  database..." is not linked to "Ledger DB" (no alias declared), and "The staging cluster
  of Search DB..." becomes a new entity and loses the staging scope.
- The LLM extractor has not been measured: no API key was available. To measure it, set
  `MEMORYMESH_EXTRACTOR`, `MEMORYMESH_LLM_MODEL` and the provider's key in the environment
  and run `.venv/bin/python -m eval.run --env-extractor`. The LLM extractor falls back to
  the rule-based one when a call fails, so check that calls succeeded before reporting.
- 86 statements is small. Precision and recall on 2 to 13 labels per action move a lot
  with one case.
- **Versions of any product (Decision 49, post-hoc after held-out v2)** did not change any
  number above (re-run: core 59/60, paraphrase 15/26, all 74/86). On the extraction dev
  set (`.venv/bin/python -m eval.extraction`), 14 new `version_any` items, written by the
  developer with no product or sentence from held-out v2, score 14/14. The code before
  the change scores 3/14 on them (only the three "not a version" items). The whole dev set
  is 76/76. These are development cases, not an independent measure. Held-out v2 was not
  re-run; its official score stays 9/30.
- **A favourite is a preference (Decision 50, post-hoc after held-out v2)** did not change
  any number above. Two extraction dev labels were changed with it (favourite_language and
  favourite_city became `prefers` with a use), and the dev set stays 76/76.
- **A home or office must be a place (Decision 54, fixed post-hoc after held-out v2; not
  one of its items)** did not change any number above (re-run: core 59/60, paraphrase
  15/26, all 74/86; extraction dev 76/76; retrieval validation 33/33). The plan words it
  adds to `NOT_PRODUCTS` also stop two wrong writes that Decision 49 had introduced
  ("moved to Q3" as `uses_q_version`, "moved to Release 5" as `uses_release_version`).

# Retrieval benchmark (v2, item 4)

Does `ask()` answer correctly, keep the constraints of the question (subject, predicate,
scope, preference use, date), and abstain when memory has no answer?

```bash
.venv/bin/python -m eval.questions                 # validation set
.venv/bin/python -m eval.questions --sweep         # validation set, floors 0.00 to 1.00
.venv/bin/python -m eval.questions --split test    # test set: run once, already done
```

- `questions_dev.yaml` (validation, 33 questions) and `questions_test.yaml` (test, 33
  questions) each load their own memory (14 statements, different entities and values)
  into a fresh in-memory database with the rule-based extractor.
- Question types: specific, historical, context, profile, and no_memory (should
  abstain). Two historical/context questions in each set should also abstain.
- Both sets were written before the item 4 code. The relevance floor was tuned on the
  validation set only. The choice rule was fixed before the sweep: the midpoint of the
  widest band of consecutive floors with the best validation accuracy.

## Results

Measured on 7 December 2026.

| Split | Questions | Before item 4 | After item 4 | Wrong answers after |
|---|---:|---:|---:|---:|
| validation | 33 | 25 (8 wrong answers) | 33 | 0 |
| test (run once) | 33 | not run | 33 | 0 |

- **Before** is the code at `bf9e9e3`, validation only. The test set was not run before
  item 4, so that it was run exactly once.
- **The floor.**
  - With whole-text cosine relevance, no floor gave more than 32/33 on validation.
    "Who is in Bengaluru?" scored 0.16 and "Who won the World Cup?" scored 0.31.
  - Relevance was changed to word coverage (ARCHITECTURE Decision 45). The sweep then
    gave 33/33 for every floor from 0.30 to 1.00.
  - The fixed rule picks the midpoint, **0.65**. Only 8 validation questions go through
    the search path, so the data bounds the floor from below (above about 0.25) and
    hardly at all from above.
- **The single test run.** It was done at the item 4 code before one more change:
  first-person questions ("Where do I live?") now map to the `user` entity. That change
  applies only when a `user` entity exists; the test memory has none, so it cannot change
  any test result. The test set was not re-run.
- **How to read 33/33.**
  - The same author wrote both question sets, the system and the labels. The phrasing
    of the two sets is similar.
  - So these numbers show that the implemented question shapes behave as designed. They
    are not an estimate of accuracy on other people's questions.
  - Known gaps that neither set covers:
    - "Where does Rita work?" maps to the team predicate (`works_in`), not the employer.
    - A history question with no subject abstains.
    - A question that matches a claim only through words outside the claim's
      subject/predicate/value (for example a synonym) abstains.
- **After the test run (post-hoc after held-out v2, Decision 49).** The question parser
  now also reads "MySQL version" and "version of MySQL" for products without a spec of
  their own. The validation set re-run is still 33/33. The test set was not re-run.
  Decision 50 sends "favourite <thing>" questions to the preference path. Validation is
  still 33/33. The diagnostic with no floor went from 28 to 29, because "What is Server B's
  favourite opera?" now abstains there without needing the floor.
