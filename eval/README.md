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
