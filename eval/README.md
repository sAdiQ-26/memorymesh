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

Measured on 6 December 2026 with the rule-based extractor (commit after `6af5904`).

| Split | Sequences | Statements | Correct | Accuracy |
|---|---:|---:|---:|---:|
| core | 27 | 60 | 60 | 1.00 |
| paraphrase | 15 | 26 | 13 | 0.50 |
| all | 42 | 86 | 73 | 0.85 |

Per action, all statements:

| Action | Labelled | Predicted | Correct | Precision | Recall |
|---|---:|---:|---:|---:|---:|
| ADD | 41 | 40 | 37 | 0.93 | 0.90 |
| COEXIST | 6 | 5 | 5 | 1.00 | 0.83 |
| CONTRADICT | 4 | 4 | 4 | 1.00 | 1.00 |
| CORROBORATE | 11 | 10 | 10 | 1.00 | 0.91 |
| REFINE | 3 | 2 | 2 | 1.00 | 0.67 |
| REJECT | 6 | 6 | 6 | 1.00 | 1.00 |
| RETROACTIVE_INSERT | 2 | 2 | 2 | 1.00 | 1.00 |
| SUPERSEDE | 13 | 7 | 7 | 1.00 | 0.54 |
| UNPARSED | 0 | 10 | 0 | 0.00 | n/a |

The full per-split tables and the list of the 13 mismatches are printed by the runner.

## How to read these numbers

- **Core 60/60 is a coverage and regression check, not an accuracy estimate.** The same
  author wrote the rules and the labels, so the core split mostly confirms that the
  documented behaviour is implemented. It does catch regressions: change a rule and a
  label will fail.
- **Paraphrase 13/26 is where the system actually breaks.** Ten statements produce no
  claim at all (the extractor does not know the wording). Three produce a wrong `ADD`:
  "Kim has relocated..." creates an entity called "Kim has"; "The ledger database..." is
  not linked to "Ledger DB" because no alias was declared; "The staging cluster of
  Search DB..." becomes a new entity and loses the staging scope. Supersession recall is
  the weakest (0.54) because change verbs vary most.
- When the extractor does produce the right claim, the decision rules were right in every
  case here. The errors are extraction errors, which is the part an LLM extractor is
  meant to replace.
- The LLM extractor has not been measured: no API key was available. To measure it, set
  `MEMORYMESH_EXTRACTOR`, `MEMORYMESH_LLM_MODEL` and the provider's key in the environment
  and run `.venv/bin/python -m eval.run --env-extractor`. The LLM extractor falls back to
  the rule-based one when a call fails, so check that calls succeeded before reporting.
- 86 statements is small. Precision and recall on 2 to 13 labels per action move a lot
  with one case.
