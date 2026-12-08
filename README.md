# MemoryMesh

Conflict-aware long-term memory for AI agents (SpectoV National Hackathon '26, AI track,
problem statement SNH-AI-03).

I started this project with a simple annoyance: most AI memory tools just keep the latest
thing you said and quietly forget the rest. That works until someone moves cities, changes
jobs, or two sources disagree. Then the agent either picks one at random or mixes them up.

MemoryMesh is my attempt to fix that. Every fact is stored as a claim with two timelines:
when it was true in the world, and when the system learned it. So you can ask "what did
Server A run in March 2025?" and also "what did the system believe on May 1?" and get
honest answers to both.

The part I care about most is that the LLM never gets the final say. It can help pull
facts out of text, but a set of plain, deterministic rules decides which claim wins, and
every decision is logged with its evidence. If the system doesn't know something, it says
so instead of guessing.

It's not perfect. The known gaps are listed in [docs/LIMITATIONS.md](docs/LIMITATIONS.md),
and I'd rather show them than hide them.

**Contents:** [What it does](#what-it-does) · [Quick start](#quick-start) ·
[The demo](#the-demo) · [The UI](#the-ui) · [API](#api) · [Architecture](#architecture) ·
[Configuration](#configuration) · [What has been verified](#what-has-and-has-not-been-verified) ·
[Audit V2 fixes](#audit-v2-fixes) · [Project layout](#project-layout) ·
[How I built this](#how-i-built-this) · [Tools](#tools-and-third-party-technology)

Most agent memory is an append-only pile of text: when two memories disagree, the agent
gets both and guesses. MemoryMesh decides what to do with every new statement **when it
arrives**, and records why.

```
Jan 2025, ops wiki:    "Server A uses Python 3.10."        -> ADD
Jun 2025, deploy log:  "Server A migrated to Python 3.12." -> SUPERSEDE
                        3.10 is kept, with its validity closed at June 2025

"What does Server A run?"                      -> 3.12
"What did it run as of March 2025?"            -> 3.10
"What did the system believe on May 1?"        -> 3.10, and it was still considered current
"What is Server A's favourite opera?"          -> no answer (abstains, with the reason)
```

For each statement it chooses one action: **ADD**, **CORROBORATE**, **SUPERSEDE**,
**RETROACTIVE_INSERT**, **REFINE**, **COEXIST**, **CONTRADICT**, **REJECT** or **END** (a
negation closes the claim it denies). The choice is made by an ordered list of 14 named
rules, not by a model, so every decision is reproducible and explained in an audit log.
A sentence the system cannot read is reported as **not understood**, with a reason, and
can be retried. It is never silently dropped.

## What it does

| Capability | How |
|---|---|
| Temporal validity | Every claim has a validity window. Old values are closed, never deleted. |
| Bitemporal queries | "What was true in March?" and "what did we believe in March?" are different questions with different answers. |
| Late-arriving facts | "It briefly ran 3.11 in April", learned in July, is inserted into the past timeline. Arrival order does not change the final timeline. |
| Context | Postgres 16 in staging and Postgres 14 in production coexist. A preference can have a use: "prefers Python for data work" and "prefers Rust for services" coexist. |
| Contradictions | Two credible sources that disagree about the same period are both kept, marked contested and penalised until someone resolves the conflict (or, opt-in, until one side's evidence clearly dominates). A hedged statement ("maybe Rita moved to Pune") can dispute a firm claim but never replace it. |
| Negation | "Server R no longer runs Python 3.9" and "Kiran left Flipkart" close the matching claim at the statement's date (END). A negation is never stored as a positive fact. "Never" is logged, not applied (see `docs/adr/0006`). |
| Rejection | Hearsay against well-supported facts, and temporally impossible claims, are stored as rejected with a reason. Enough independent weak sources saying the same thing pool their support and can contest a claim. |
| No silent loss | Each sentence and clause gets its own outcome (accepted, corroborated, superseded, rejected, disputed, ended, nothing to close, ambiguous, not understood). The response says when an input was only partly understood; a failed segment can be edited and retried. |
| Confidence | Source reliability × extraction confidence, combined across independent sources with noisy-OR, reduced by open contradictions, decayed over time when read. |
| Dependencies | "Supports legacy-auth-lib (requires Python <= 3.11)" is flagged stale when Python moves to 3.12, and cleared if the condition holds again. A question about an earlier date is judged against the values at that date. |
| Retrieval | Every constraint of a question (subject, attribute, scope, preference use, date) is kept. When memory has no answer, the system abstains and says why. |
| Provenance | Every answer comes with its sources, the message reference, validity window, confidence and open conflicts. Every change writes a decision-log row. |
| Agent tools | `remember`, `recall`, `explain` with JSON tool schemas, and a chat loop that shows answers changing as memory learns. |
| Measured | Hand-graded held-out sets, written by the project owner and run once each, plus labelled decision, extraction and retrieval benchmarks (`eval/`). The numbers are below, including the weak ones. |

## Quick start

Requires Python 3.12 or newer (tested on 3.14 only). No API keys, no network needed after
installation.

```bash
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"

.venv/bin/python -m memorymesh.demo     # run the demo scenario, print the report
.venv/bin/python -m pytest -q           # 812 tests, offline
.venv/bin/python -m eval.run            # decision benchmark: precision and recall per action
.venv/bin/python -m eval.extraction     # extraction development set
.venv/bin/python -m eval.questions      # retrieval validation set
.venv/bin/python -m eval.latency        # request latency at 25/100/250 claims
.venv/bin/python -m memorymesh.agent --demo   # an agent's answers changing as memory learns
.venv/bin/python -m memorymesh.api      # API + UI on http://127.0.0.1:8000
```

Open http://127.0.0.1:8000 and press **Load demo scenario**. Interactive API docs are at
`/docs`. A five-minute walkthrough is in `docs/DEMO_SCRIPT.md`.

## The demo

`python -m memorymesh.demo` replays `memorymesh/demo/scenario.yaml` (16 statements, then
11 questions) and prints each decision with its rule and reason. It exits non-zero if any
expectation in the scenario is not met (33 checks). It covers nine cases:

1. **Supersession**: Server A, Python 3.10 → 3.12.
2. **Retroactive insert**: a log arriving in July says it briefly ran 3.11 in April. The
   timeline becomes 3.10, 3.11, 3.10 (resumed), 3.12.
3. **Context coexistence**: Orders DB runs Postgres 16 in staging and 14 in production.
4. **Unresolved contradiction**: HR says Alice's office is in Berlin; the office directory
   says Munich, for the same date. Both are contested.
5. **Rejection**: "I heard Server A runs Python 2.7 now" from a rumour channel, and a
   claim dated before Server C existed.
6. **Corroboration**: three sources agree on Server B. One claim, three pieces of evidence.
7. **Refinement**: "Bob works in Engineering" → "the Platform team in Engineering".
8. **Dependency staleness**: the library claim is flagged when Python is upgraded.
9. **Bitemporal queries**: true now, true in March, believed on May 1.

## The UI

One static page (Cytoscape.js from a CDN, no build step), served by the API at `/`.

- **Two workspaces.** The page shows your data by default (badge "Your data"). **Load
  demo scenario** runs the demo in a separate in-memory workspace (badge "Demo data (in
  memory)") whose clock is fixed at the scenario's date, 2025-09-01. **Exit demo**
  discards it and returns to your data. Your data and your clock are never touched by
  the demo.
- The graph shows entities, claims and their relations. Claim colour is its status:
  active, superseded, refined, contested, rejected, retracted, stale.
- Click a claim for its provenance, decision history, and how the system's belief in it
  changed over time. Click an entity for everything recorded about it.
- **Ask**: natural-language questions, with the reason when the system abstains. After a
  question about one fact, a **time slider** re-asks it at any date; "only what was known
  then" switches to what the system believed on that date.
- **Conflicts**: resolve a contradiction by hand. **Decisions**: the audit log, with a
  **Retry** button on rows that were not understood. **Add**: ingest a statement; each
  segment shows its outcome, and a segment that was not understood can be edited and
  retried. **Demo**: the step-by-step report.

The graph needs internet access once to load Cytoscape.js; everything else works offline.

## API

Every route uses your real data unless the request sends the header
`X-MemoryMesh-Workspace: demo`. No header always means the real workspace.

| Method and path | Purpose |
|---|---|
| `POST /ingest` | Ingest a statement; returns one outcome per claim or segment, and whether the input was only partly understood |
| `POST /ingest/batch` | Ingest several statements in order, as one transaction |
| `POST /ingest/retry/{decision_id}` | Retry a segment that was not understood, as it was or with edited text |
| `GET /query` | `q=` natural language, or `subject`, `predicate`, `context`, `as_of_valid_time`, `as_of_record_time` |
| `GET /claims/{id}` | A claim with evidence, decisions, revisions, edges, dependencies |
| `GET /entities`, `POST /entities` | List entities; declare one with aliases and an `exists_from` date |
| `GET /entities/{id}/timeline` | Everything ever recorded about an entity |
| `POST /dependencies/recheck` | Re-check dependencies now (for changes dated in the future) |
| `GET /conflicts` | Contradictions (`status=open`, `resolved` or `all`) |
| `POST /conflicts/{id}/resolve` | `keep_a`, `keep_b` or `keep_both` |
| `GET /graph` | The memory graph as Cytoscape.js elements |
| `GET /decisions` | The audit log, newest first |
| `GET /rules`, `GET /predicates`, `GET /health` | The rule order, the predicate registry, runtime info |
| `POST /demo/run`, `POST /demo/reset` | Load the demo scenario into the demo workspace; empty the demo workspace. They never touch real data, whatever header they get |

```bash
curl -s -X POST localhost:8000/ingest -H 'content-type: application/json' -d '{
  "text": "Server A migrated to Python 3.12.",
  "source": {"name": "deploy log", "kind": "log"},
  "event_time": "2025-06-01T00:00:00"
}'

curl -s 'localhost:8000/query?subject=Server%20A&predicate=uses_python_version&as_of_valid_time=2025-03-01'
curl -s --get localhost:8000/query --data-urlencode 'q=What Python version did Server A use as of March 2025?'
```

## Architecture

- **Extract.** Each statement arrives with its source and is split into atomic claims
  (subject, predicate, value, time, scope, conditions). The rule-based extractor is the
  default; an LLM extractor is optional.
- **Rules decide.** The entity is resolved and the believed claims for the same subject
  and predicate are loaded. The conflict engine runs 14 ordered rules, first match wins,
  and picks one of the nine actions.
- **Apply and audit.** The claim, its evidence, edges and any conflict are written;
  confidence is recomputed from evidence and open conflicts; a claim revision and one
  decision-log row are written. Timeline insertion is pure arithmetic, so the final
  timeline does not depend on arrival order. Claims whose dependencies point at the
  changed slot are then re-checked and marked stale or cleared.
- **Retrieve or abstain.** SQLite is the only state; the networkx graph is a read-only
  view rebuilt from it. The query service answers for now, as of a valid time, or as of a
  record time. When nothing is relevant enough, it abstains and says why.

Full design, invariants and the 63 numbered decisions: [ARCHITECTURE.md](ARCHITECTURE.md).
Key decisions one by one: [docs/adr/](docs/adr/).

## Configuration

Everything is optional; see `.env.example`. By default the system uses the rule-based
extractor, a local hashing embedder and a SQLite file (`memorymesh.db`). `.env` files are
not loaded automatically; set the variables in the process environment.

- `MEMORYMESH_EXTRACTOR=anthropic|openai` with `MEMORYMESH_LLM_MODEL` and the matching
  API key switches claim extraction to an LLM. It falls back to the rule-based extractor
  if a call fails. **This path has never been run against a real API** (see below).
- `MEMORYMESH_JUDGE=llm` lets an LLM break ties on same-period contradictions. The rules
  still make every other decision.
- `MEMORYMESH_DB_URL` points at another database.
- `MEMORYMESH_AUTO_RESOLVE=1` turns on the `resolve_dominant_evidence` policy: a conflict
  is settled when one side's support leads by at least 0.15. Off by default.

Writes are serialised per workspace with an in-process lock; run a single worker process.

## What has and has not been verified

Every number here comes from a command in this repository, run on 7 December 2026 at the
commit that last changed it. `docs/FINAL_REPORT.md` has the full account.

- **Tests and demo:** `pytest -q` gives 812 passed. `python -m memorymesh.demo` passes 33
  of 33 checks. Both run offline with no keys on Python 3.14.
- **Independent audits:** the submitted version (`9a398f0`) scored 70/100. A second audit
  scored the v2 code (`f1f0ad1`) at 75/100. Nine of its findings were fixed afterwards
  (below). Those fixes have no independent score.
- **Search latency** (`python -m eval.latency`, median of 7 requests on one machine): a
  search over 25 / 100 / 250 claims takes 3.4 / 6.1 / 9.1 ms, down from 11.4 / 42.8 /
  106.7 ms. This is a diagnostic of growth on in-memory SQLite, not a capacity test.
- **Held-out sets: the only independent measures.** Each set has 30 items, written by
  the project owner. Each was kept out of the repository, not read during development,
  run once and graded by hand.
  - **v1: 7/30 strict PASS** (`eval/heldout_results.md`). It stored 6 false claims across
    5 items.
  - **v2: 9/30 strict PASS** (`eval/heldout_v2_results.md`). It stored 0 false claims
    and gave 0 wrong answers. Most of its failures are sentences it reported as not
    understood.
  - The two sets have different items, so 7 → 9 is not a controlled comparison. Fixes
    made after reading a set are labelled post-hoc, and neither set was re-run.
- **Decision benchmark** (`eval/README.md`): core 59/60, paraphrase 15/26, all 74/86.
  The same author wrote the rules and the core labels, so core is a regression check,
  not an accuracy estimate. The one core miss is a deliberate change of meaning
  (`docs/adr/0007`), and the label was not edited.
- **Extraction development set:** 76/76. These are development cases, not a measure.
- **Retrieval:** the validation set gives 33/33, and the test set, run once, gave 33/33.
  The same author wrote both sets and the system, so these show that the designed
  question shapes work. They do not estimate accuracy on other people's questions.
- **Not verified:**
  - The Anthropic and OpenAI code paths have unit tests with a stubbed HTTP layer only.
    They have never called a real API, and the LLM extractor has never been measured.
  - Postgres has not been run. Python 3.12 and 3.13 are allowed but were not tested.
- **What the rule-based extractor reads:**
  - versions of any capitalised product;
  - homes and offices;
  - employers;
  - teams and departments;
  - preferences (with a use, and "favourite X is Y");
  - supported libraries, spoken languages, birthplace;
  - "X's attribute is value";
  - negation, hedging, first person ("I", "my") and relative dates.

  Other wording is reported as not understood. This is the main limit: most held-out
  failures are wording it has no pattern for.

[`docs/LIMITATIONS.md`](docs/LIMITATIONS.md) lists the known limitations in full.

## Audit V2 fixes

The second independent audit scored `f1f0ad1` at 75/100: Technical 21/25, Innovation
14/20, Problem solving 17/20, User experience 12/15, Scalability 4/10, Presentation 7/10.
Nine of its findings were fixed afterwards. Each has one commit labelled "Audit fix",
with tests. None was taken from held-out data, and no held-out set was run.

| # | Finding | Commit |
|---|---|---|
| 1 | A named subject not in memory got another subject's answer. Now it abstains: "I have no memory about X." | `5b5aee7` |
| 2 | "History of X in 2024" listed other years. Now only claims valid then | `9a1d59b` |
| 3 | A retry lost the failed segment's scope, ref and start date. Now restored | `2d74492` |
| 4 | Copied evidence (resumed timeline, pooled support) lost its ref and method. Now every field is copied | `bc29c35` |
| 5 | "Where is X based?" read the office slot, while "X is based in" writes home for a person. Now the same slot | `dc7b657` |
| 6 | Search cost: 108.63 ms at 250 claims. Now 9.0 ms (word cache, 50-claim shortlist, floor 0.65 kept) | `6fcf38d` |
| 7 | Out-of-order replay showed two "active" values. Now the last revision written is used | `c1f97e8` |
| 8 | A past time asked with a later record cutoff showed a warning from after that time. Now judged at the time asked, with what was known by the cutoff | `42de74f` |
| 9 | The LLM path called an input "complete" when the model skipped a sentence. Now a skipped clause falls back to the rules or is reported as not understood | `8d7a935` |

| Measure | Before (`f1f0ad1`) | After (`8d7a935`) |
|---|---:|---:|
| Tests | 758 | 812 |
| Demo checks | 33 / 33 | 33 / 33 |
| Decision benchmark, core / paraphrase | 59/60, 15/26 | 59/60, 15/26 |
| Retrieval validation | 33 / 33 | 33 / 33 |
| Search at 25 / 100 / 250 claims, ms (before: at `dc7b657`, just before fix 6) | 11.4 / 42.8 / 106.7 | 3.4 / 6.1 / 9.1 |

The trade-offs are in `docs/FINAL_REPORT.md` ("Audit V2 fixes"). Among them:
- a retry is recorded when it happens, not at the original record time;
- the shortlist is lexical;
- LLM coverage is checked per clause, and only with scripted model replies.

## Project layout

```
memorymesh/
  core/        models (SQLAlchemy), schemas (Pydantic), predicate registry, time helpers, db
  extraction/  Extractor and ConflictJudge interfaces; rule-based and LLM implementations
  engine/      rules, conflict engine, timeline insertion, confidence, dependencies, pipeline
  graph/       networkx view rebuilt from the database
  retrieval/   query service, natural-language parser, ranking, embeddings
  api/         FastAPI app, routes and workspaces (real and demo)
  agent/       remember / recall / explain tools and a small chat loop
  ui/          the static page
  demo/        scenario.yaml and the runner
eval/          decision, extraction and retrieval benchmarks; held-out runner and graded results
tests/         812 tests
docs/
  adr/             one record per key design decision
  DEMO_SCRIPT.md   ten scenes, under five minutes
  FINAL_REPORT.md  what changed after the evaluation, with every number and its command
  INTERVIEW_QA.md  ten questions a reviewer is likely to ask, with answers
  LIMITATIONS.md   known limitations and what I would build next
  MemoryMesh_Presentation.pptx   the presentation (ten slides), also as .pdf
  SUBMISSION_CHECKLIST.md        what to submit, tonight's plan and the video plan
ARCHITECTURE.md  design, invariants, formulas and the numbered list of design decisions
RESEARCH.md      prior art (Zep/Graphiti, Mem0, Letta, LangMem, Cognee, AGM, TMS)
```

Presentation: [`docs/MemoryMesh_Presentation.pptx`](docs/MemoryMesh_Presentation.pptx)
(PDF: [`docs/MemoryMesh_Presentation.pdf`](docs/MemoryMesh_Presentation.pdf)).
Submission checklist: [`docs/SUBMISSION_CHECKLIST.md`](docs/SUBMISSION_CHECKLIST.md).

## How I built this

I designed and planned MemoryMesh: the problem framing and the architecture. I decided
every design question in `docs/adr/`; some were first proposed by Claude. I set the rules the work followed (one commit per change, tests
always green, no deleted tests, no invented numbers), wrote both held-out sets, and
reviewed every change before it was committed. Most of the code, tests and documentation
was written by Claude (Claude in Cursor for the base version, then Claude Code) working
from my instructions and reviews. The first independent evaluation was done with Codex.

## Tools and third-party technology

- Libraries: FastAPI, Pydantic, SQLAlchemy, networkx, PyYAML, uvicorn, httpx, pytest,
  Cytoscape.js.
- No LLM is called at runtime in the default configuration, and none was used to produce
  the demo output or any number above: they are computed by the code in this repository.
