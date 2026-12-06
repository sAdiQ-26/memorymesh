# MemoryMesh

Conflict-aware long-term memory for AI agents (SpectoV National Hackathon '26, AI track,
problem statement SNH-AI-03).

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
```

For each statement it chooses one action: **ADD**, **CORROBORATE**, **SUPERSEDE**,
**RETROACTIVE_INSERT**, **REFINE**, **COEXIST**, **CONTRADICT** or **REJECT**. The choice
is made by an ordered list of twelve named rules, not by a model, so every decision is
reproducible and explained in an audit log.

## What it does

| Capability | How |
|---|---|
| Temporal validity | Every claim has a validity window. Old values are closed, never deleted. |
| Bitemporal queries | "What was true in March?" and "what did we believe in March?" are different questions with different answers. |
| Late-arriving facts | "It briefly ran 3.11 in April", learned in July, is inserted into the past timeline. Arrival order does not change the final timeline. |
| Context | Postgres 16 in staging and Postgres 14 in production coexist. |
| Contradictions | Two credible sources that disagree about the same period are both kept, marked contested and penalised until someone resolves the conflict. |
| Rejection | Hearsay against well-supported facts, and temporally impossible claims, are stored as rejected with a reason. |
| Confidence | Source reliability × extraction confidence, combined across independent sources with noisy-OR, reduced by open contradictions, decayed over time when read. |
| Dependencies | "Supports legacy-auth-lib (requires Python <= 3.11)" is flagged stale when Python moves to 3.12, and cleared if the condition holds again. |
| Provenance | Every answer comes with its sources, validity window, confidence and open conflicts. Every change writes a decision-log row. |

## Quick start

Requires Python 3.12 or newer. No API keys, no network needed after installation.

```bash
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"

.venv/bin/python -m memorymesh.demo     # run the demo scenario, print the report
.venv/bin/python -m pytest -q           # 209 tests, offline
.venv/bin/python -m memorymesh.api      # API + UI on http://127.0.0.1:8000
```

Open http://127.0.0.1:8000 and press **Load demo scenario**. Interactive API docs are at
`/docs`.

## The demo

`python -m memorymesh.demo` replays `memorymesh/demo/scenario.yaml` (16 statements, then
11 questions) and prints each decision with its rule and reason. It exits non-zero if any
expectation in the scenario is not met. It covers nine cases:

1. **Supersession**: Server A, Python 3.10 → 3.12.
2. **Retroactive insert**: a log arriving in July says it briefly ran 3.11 in April. The
   timeline becomes 3.10, 3.11, 3.10 (resumed), 3.12.
3. **Context coexistence**: Orders DB runs Postgres 16 in staging and 14 in production.
4. **Unresolved contradiction**: HR says Alice's office is Berlin; the office directory
   says Munich, for the same date. Both are contested.
5. **Rejection**: "I heard Server A runs Python 2.7 now" from a rumour channel, and a
   claim dated before Server C existed.
6. **Corroboration**: three sources agree on Server B. One claim, three pieces of evidence.
7. **Refinement**: "Bob works in Engineering" → "the Platform team in Engineering".
8. **Dependency staleness**: the library claim is flagged when Python is upgraded.
9. **Bitemporal queries**: true now, true in March, believed on May 1.

## The UI

One static page (Cytoscape.js from a CDN, no build step), served by the API at `/`.

- The graph shows entities, claims and their relations. Claim colour is its status:
  active, superseded, refined, contested, rejected, retracted, stale.
- Click a claim for its provenance, decision history, and how the system's belief in it
  changed over time. Click an entity for everything recorded about it.
- **Ask**: natural-language questions. **Conflicts**: resolve a contradiction by hand.
  **Decisions**: the audit log. **Add**: ingest a new statement. **Demo**: the step-by-step
  report.

The graph needs internet access once to load Cytoscape.js; everything else works offline.

## API

| Method and path | Purpose |
|---|---|
| `POST /ingest` | Ingest one statement; returns the decision for each claim in it |
| `POST /ingest/batch` | Ingest several statements in order, as one transaction |
| `GET /query` | `q=` natural language, or `subject`, `predicate`, `context`, `as_of_valid_time`, `as_of_record_time` |
| `GET /claims/{id}` | A claim with evidence, decisions, revisions, edges, dependencies |
| `GET /entities`, `POST /entities` | List entities; declare one with aliases and an `exists_from` date |
| `GET /entities/{id}/timeline` | Everything ever recorded about an entity |
| `GET /conflicts` | Contradictions (`status=open`, `resolved` or `all`) |
| `POST /conflicts/{id}/resolve` | `keep_a`, `keep_b` or `keep_both` |
| `GET /graph` | The memory graph as Cytoscape.js elements |
| `GET /decisions` | The audit log, newest first |
| `GET /rules`, `GET /predicates`, `GET /health` | The rule order, the predicate registry, runtime info |
| `POST /demo/run`, `POST /demo/reset` | Load the demo scenario; clear everything |

```bash
curl -s -X POST localhost:8000/ingest -H 'content-type: application/json' -d '{
  "text": "Server A migrated to Python 3.12.",
  "source": {"name": "deploy log", "kind": "log"},
  "event_time": "2025-06-01T00:00:00"
}'

curl -s 'localhost:8000/query?subject=Server%20A&predicate=uses_python_version&as_of_valid_time=2025-03-01'
curl -s --get localhost:8000/query --data-urlencode 'q=What Python version did Server A use as of March 2025?'
```

## Configuration

Everything is optional; see `.env.example`. By default the system uses the rule-based
extractor, a local hashing embedder and a SQLite file (`memorymesh.db`).

- `MEMORYMESH_EXTRACTOR=anthropic|openai` with `MEMORYMESH_LLM_MODEL` and the matching
  API key switches claim extraction to an LLM. It falls back to the rule-based extractor
  if a call fails.
- `MEMORYMESH_JUDGE=llm` lets an LLM break ties on same-period contradictions. The rules
  still make every other decision.
- `MEMORYMESH_DB_URL` points at another database.

## What has and has not been verified

- Verified: the 209 tests and the demo run offline with no keys. The UI was loaded in a
  browser with the demo scenario, and the claim detail and Ask panels were checked.
- Not verified: the Anthropic and OpenAI code paths have unit tests with a stubbed HTTP
  layer only. They have never been run against the real APIs. Postgres has not been run.
- The rule-based extractor understands a fixed set of sentence patterns (versions,
  offices, teams, libraries, languages, birthplace, and "X's attribute is value"). Text
  outside those patterns is logged as `UNPARSED` and not stored.

`HANDOFF.md` lists the known limitations in full.

## Project layout

```
memorymesh/
  core/        models (SQLAlchemy), schemas (Pydantic), predicate registry, time helpers, db
  extraction/  Extractor and ConflictJudge interfaces; rule-based and LLM implementations
  engine/      rules, conflict engine, timeline insertion, confidence, dependencies, pipeline
  graph/       networkx view rebuilt from the database
  retrieval/   query service, natural-language parser, ranking, embeddings
  api/         FastAPI app and routes
  ui/          the static page
  demo/        scenario.yaml and the runner
tests/         209 tests
ARCHITECTURE.md  design, formulas and the list of design decisions
RESEARCH.md      prior art (Zep/Graphiti, Mem0, Letta, LangMem, Cognee, AGM, TMS)
CLAUDE.md        guide for an AI assistant continuing this work
HANDOFF.md       what is done, known limitations, next steps
```

## Tools and third-party technology

- Libraries: FastAPI, Pydantic, SQLAlchemy, networkx, PyYAML, uvicorn, httpx, pytest,
  Cytoscape.js.
- AI assistance: the base version of this code, its tests and its documentation were
  written with an AI coding agent (Claude, in Cursor) under my direction. Update this
  section if other tools are used later.
- No LLM is called at runtime in the default configuration, and none was used to produce
  the demo output: the demo results are computed by the code in this repository.
