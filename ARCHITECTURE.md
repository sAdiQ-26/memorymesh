# MemoryMesh architecture

## 1. Overview

```
 statement + source
        |
        v
  EXTRACT            text -> atomic claims (subject, predicate, value, time, scope, conditions)
        |            RuleBasedExtractor by default; LLM extractor optional
        v
  CANDIDATE MATCH    resolve the entity; load believed claims for the same
        |            subject + predicate ("slot" = same scope, plus other scopes)
        v
  CLASSIFY           ConflictEngine: 14 ordered rules, first match wins
        |            -> ADD / CORROBORATE / SUPERSEDE / RETROACTIVE_INSERT /
        |               REFINE / COEXIST / CONTRADICT / REJECT / END
        v
  APPLY + AUDIT      write claim, evidence, edges, conflict; recompute confidence;
        |            append claim_revisions; write one decision_log row
        v
  PROPAGATE          re-check claims whose dependencies point at the changed slot
                     -> MARK_STALE / CLEAR_STALE (each its own decision_log row)

  SQLite (source of truth)  -->  networkx graph (rebuilt on demand)  -->  API / UI
                            -->  QueryService (current, as-of valid time, as-of record time)
```

The database is the only state. The graph is a read-only view rebuilt from the `edges`
table whenever it is needed, so the two cannot drift apart.

Module map:

| Package | Contents |
|---|---|
| `core/models.py` | SQLAlchemy tables and enums |
| `core/predicates.py` | Predicate registry, value normalisation and comparison |
| `core/timeutil.py` | Clock, date parsing, window helpers |
| `core/schemas.py` | Pydantic models for the API and query results |
| `extraction/` | `Extractor` and `ConflictJudge` protocols; rule-based and LLM implementations; entity resolution |
| `engine/rules.py` | The rules (pure functions) and their order |
| `engine/temporal.py` | `plan_insertion`: pure timeline arithmetic |
| `engine/confidence.py` | Confidence formulas |
| `engine/dependencies.py` | Dependency checks and staleness propagation |
| `engine/pipeline.py` | `IngestionPipeline`: orchestration and all writes |
| `graph/graph_store.py` | networkx view, lineage, dependents, Cytoscape export |
| `retrieval/` | `QueryService`, natural-language parser, ranking, embeddings |
| `api/` | FastAPI factory, routes, serializers |
| `agent/` | `remember` / `recall` / `explain` tools, their JSON schemas, a chat loop |
| `demo/` | Scenario and runner |
| `eval/` (top level) | Labelled decision benchmark and its runner |

### Invariants

Every change must keep these ten; the ADRs cite them by number. The same list is in
`docs/dev/CLAUDE.md`, the guide for AI assistants.

1. **Claims are never hard-deleted.** Superseded, rejected and retracted claims stay in
   the table. The only deletion in the codebase is `reset_db` (demo reset, tests).
2. **Every state change writes a `decision_log` row** with the rule name and a
   human-readable reason. Ingest, staleness changes and manual resolutions all do.
3. **Every change to a claim's window, status, confidence or stale flag appends a
   `claim_revisions` row** (call `store.snapshot`). Record-time queries depend on it.
4. **All tests pass offline with no API keys.** The demo and every test use
   `RuleBasedExtractor` and `HashingEmbedder`. Never make a test call a real API.
5. **The rules decide.** An LLM may extract claims and may act as `ConflictJudge` on
   same-period contradictions. It must not write to the database or pick the action
   anywhere else. If you add LLM judgment, add it behind an interface and keep the
   deterministic path as the default.
6. **Stored confidence is recomputed** from evidence and open conflicts
   (`confidence.recompute`), never incremented. Time decay is applied at read time only
   and never written back.
7. **The database is the source of truth.** The networkx graph is rebuilt from the
   `edges` table and is never written to.
8. **Datetimes are naive UTC; windows are half-open** `[valid_from, valid_to)`. Convert
   input with `timeutil.to_naive_utc`.
9. **Rules are pure functions.** They read a `RuleContext` and return a `Decision`. All
   writes happen in the pipeline.
10. **The final timeline does not depend on arrival order.** The permutation test in
    `tests/test_conflict_engine.py` guards this.

## 2. Data model

A **claim** is one atomic statement: `(subject entity, predicate, value)` with a scope and
two kinds of time.

| Table | Purpose |
|---|---|
| `entities` | Canonical name, aliases, type, optional `exists_from` |
| `sources` | Name, kind, reliability (0 to 1) |
| `claims` | The statement, validity window, status, stale flag, stored confidence, links to the claims it supersedes or refines |
| `claim_evidence` | One row per statement supporting a claim: source, raw text, extraction confidence, event time |
| `claim_revisions` | Append-only snapshots of a claim's mutable state (window, status, confidence, stale flag), each with the record time and the decision that caused it |
| `edges` | Typed graph edges: SUPERSEDES, REFINES, CONTRADICTS, COEXISTS_WITH, DEPENDS_ON, DERIVED_FROM, SUPPORTS (source→claim), ABOUT (claim→entity) |
| `conflicts` | A contradiction between two claims: open or resolved, and how |
| `dependencies` | A condition a claim rests on: `(entity, predicate) operator value` |
| `decision_log` | One row per decision: action, rule, reason, input text, affected claims, confidence before and after |

**Statuses**: `active`, `superseded`, `refined`, `contested` are *believed* (they can
answer a query for the right time). `rejected` and `retracted` are stored but never
believed. **Stale is a flag**, not a status: a stale claim is still active, with a warning.

**Two time axes.**

- *Valid time* (`valid_from`, `valid_to`): when the fact held in the world. Windows are
  half-open, `[valid_from, valid_to)`; `valid_to = NULL` means "still holds".
- *Record time* (`recorded_at`, and `claim_revisions.recorded_at`): when the system
  learned or changed something.

`claim_revisions` is what makes "what did the system believe on May 1?" exact: the query
takes, for each claim, the latest revision recorded on or before May 1, and ignores claims
recorded later. All datetimes are naive UTC.

**Predicate registry** (`core/predicates.py`). Each predicate declares:

| Field | Effect |
|---|---|
| cardinality (single or multi) | Single: a new different value competes with the old one. Multi: values coexist. |
| time-varying | Whether a later different value is a change over time (supersession) or a contradiction. |
| half-life (days) | Time decay of confidence. |
| value type | `version` (3.11 is more specific than 3), `org_path` (Engineering/Platform is more specific than Engineering), `string`. |

Registered: `uses_python_version`, `uses_postgres_version`, `uses_node_version`,
`office_location`, `works_in`, `supports_library`, `speaks_language`, `born_in`. An
unregistered predicate is treated as multi-valued and not time-varying, which is the safe
default: nothing is overwritten.

## 3. The rules

`engine/rules.py`. Each rule is a pure function `RuleContext -> Decision | None`. They are
tried in this order and the first one that returns a decision wins.

| # | Rule | Fires when | Action |
|---|---|---|---|
| 1 | `end_negated_claim` | The statement is negated ("no longer uses 3.9", "left Flipkart"). It closes the believed slot claim it denies at the statement's date; with nothing to close it logs `negation_nothing_to_close`; hedged against a firm claim, too weak (`REJECT_RATIO`), or about a timeless fact, or a "never" statement against a claim that says it held (Decision 43), it logs `negation_not_applied`. A negation is never stored as a claim | END |
| 2 | `reject_invalid_interval` | The window ends on or before it starts | REJECT |
| 3 | `reject_predates_entity` | Dated before the subject's `exists_from` | REJECT |
| 4 | `corroborate_same_value` | A believed claim in the slot, valid at that time, has the same value | CORROBORATE |
| 5 | `corroborate_less_specific` | The new value is a vaguer form of an existing one | CORROBORATE |
| 6 | `refine_more_specific` | The new value is a more specific form of an existing one, and nothing else in the slot conflicts | REFINE |
| 7 | `coexist_multi_valued` | The predicate is multi-valued and other values exist | COEXIST |
| 8 | `reject_low_credibility` | A weak statement contradicts a believed claim (thresholds below) | REJECT |
| 9 | `contradict_hedged_challenge` | The statement is hedged ("maybe", "probably"), the predicate is single-valued, and a conflicting target that is not hedged has higher effective confidence. Decided on the hedged flag, not a threshold | CONTRADICT (never SUPERSEDE) |
| 10 | `contradict_same_period` | Different value for the same period, neither clearly more credible | CONTRADICT (or COEXIST if the optional judge says compatible) |
| 11 | `extend_same_value_backward` | Same value as the next later claim, observed earlier | CORROBORATE, start moved back |
| 12 | `supersede_or_retroactive` | Single-valued, time-varying, a different value at a different time | SUPERSEDE if it becomes the latest, else RETROACTIVE_INSERT |
| 13 | `coexist_different_context` | The same attribute has a value in another scope | COEXIST |
| 14 | `add_new` | Nothing to reconcile with | ADD |

"Slot" means claims with the same subject, predicate and scope. "Targets" are the believed
slot claims whose window contains the new claim's start (for a predicate that is not
time-varying, every believed claim in the slot). A claim counts as hedged when every
statement supporting it was hedged (`ClaimEvidence.hedged`).

Thresholds for rule 8 (`rules.py`):

- `ESTABLISHED_CONFIDENCE = 0.7` and `REJECT_RATIO = 0.5`: if the strongest conflicting
  claim has stored confidence ≥ 0.7 and the new statement's strength is under half of that
  claim's effective confidence, reject.
- `MIN_CREDIBLE_STRENGTH = 0.3`: a statement weaker than 0.3 (and weaker than the claim it
  contradicts) can never overturn anything. It can still add new facts.
- **Pooled support.** Rule 8 judges `candidate.credibility`: the statement's own strength,
  or, if earlier statements of the same value were not believed on their own, the noisy-OR
  of all their independent sources together with this one (Decision 37). Three hearsay
  sources at 0.19 each pool to 0.47, enough to contest a claim at 0.81.

**Opt-in automatic resolution** (`resolve_dominant_evidence` in `rules.py`, enabled with
`IngestionPipeline(auto_resolve=True)` or `MEMORYMESH_AUTO_RESOLVE=1`). After each
ingestion, an open conflict in the same slot is settled when one side's un-penalised
support leads the other's by at least `DOMINANCE_MARGIN = 0.15`. It is logged as a RESOLVE
decision with that rule name and goes through the same code as a manual resolution (the
loser is retracted, never deleted). It is not in the `RULES` list because it settles an
existing conflict instead of classifying a statement.

"Same period" for rule 10 means: the predicate is not time-varying, or both claims have the
same `valid_from`.

The only place a language model can influence a decision is rule 10, through the optional
`ConflictJudge`. It can turn a CONTRADICT into a COEXIST. No judge is configured by default.

## 4. Timeline insertion

`engine/temporal.py: plan_insertion(timeline, valid_from, valid_to)` is pure arithmetic
over one slot's believed claims. SUPERSEDE and RETROACTIVE_INSERT are the same operation;
the name depends only on whether the new claim ends up last.

- The claim whose window contains the new start is clipped to end there (the predecessor).
- The new claim ends at its own `valid_to`, or at the start of the next later claim,
  whichever is earlier.
- If the new claim is bounded and ends before the predecessor's old end, the predecessor
  **resumes**: a continuation claim is created for the remainder, linked with DERIVED_FROM
  and given copies of the predecessor's evidence and dependencies.

Example (demo case 2), learned in July:

```
before:  3.10 [Jan 15 ------------------- Jun 1)  3.12 [Jun 1 ---
insert:  3.11 [Apr 1 - May 1)
after:   3.10 [Jan 15 - Apr 1)  3.11 [Apr 1 - May 1)  3.10 [May 1 - Jun 1)  3.12 [Jun 1 ---
```

The final timeline does not depend on arrival order (tested with all six orderings of
three statements in `tests/test_conflict_engine.py`).

## 5. Confidence

`engine/confidence.py`. Stored confidence is always recomputed from evidence and open
conflicts. It is never adjusted incrementally.

**Strength of one statement**

\[ s = \text{source reliability} \times \text{extraction confidence} \]

The rule-based extractor gives 0.95 to a pattern match, 0.8 to the generic
"X's attribute is value" pattern, and 0.6 to hedged statements ("I heard...").
Default reliability by source kind: log 0.9, api 0.9, user statement 0.8, document 0.75,
agent inference 0.5, hearsay 0.2.

**Support from independent sources (noisy-OR)**

\[ \text{support} = 1 - \prod_{i \in \text{sources}} (1 - s_i) \]

where \(s_i\) is the best strength from source \(i\). Repeating a statement from the same
source adds an evidence row but no confidence.

**Contradiction penalty**

\[ \text{confidence} = \text{support} \times \prod_{o \in \text{open opponents}} (1 - 0.5 \times \text{support}_o) \]

Each side of an open conflict is penalised by the other side's un-penalised support.
Resolving the conflict removes the penalty.

**Time decay (read time only, never stored)**

\[ \text{effective} = \text{confidence} \times 0.5^{\,\text{age} / \text{half-life}} \]

Age is measured from the last time the claim was confirmed (its latest evidence event
time) to the time asked about. Decay applies only to open-ended claims of time-varying
predicates. A closed window is a statement about the past and does not decay.

Worked numbers from the demo:

| Case | Calculation | Result |
|---|---|---|
| One source (ops wiki) | 0.8 × 0.95 | 0.76 |
| Server B, three sources | 1 − (1−0.76)(1−0.855)(1−0.8075) | 0.993 |
| Alice, contested | 0.8075 × (1 − 0.5 × 0.8075) | 0.48 each |
| Rumour about Python 2.7 | 0.2 × 0.6 = 0.12, against 0.87 effective; 0.12 < 0.5 × 0.87 | rejected |
| Server A 3.12 read on 1 Sep | 0.972 × 0.5^(88/365) | 0.82 |

## 6. Dependencies and staleness

A dependency is a condition, not a pointer to a specific claim:
`claim depends on (entity, predicate) operator value`, for example
"supports legacy-auth-lib" depends on `(Server A, uses_python_version) <= 3.11`.
Conditions come from the text ("(requires Python <= 3.11)") or the `depends_on` field.

After any decision changes a slot, `DependencyManager.reevaluate_slot` re-checks every
claim with a condition on that slot against the slot's current value:

- condition now false → `is_stale = True`, a MARK_STALE decision, a revision row
- condition true again → flag cleared, a CLEAR_STALE decision
- claims that depend on a claim that just changed are re-checked in turn (transitively)

Every ingestion first runs `recheck_all` at its record time, and `POST /dependencies/recheck`
runs it at the API clock's now. That catches a change recorded before its date (an upgrade
announced for next month): dependents are flagged once the date has arrived.

Versions are compared at the precision of the required value: 3.11.4 satisfies `<= 3.11`.

## 7. Retrieval

`retrieval/query.py: QueryService`.

- `get(subject, predicate, context, as_of_valid_time, as_of_record_time)`: reconstructs
  each claim's state at the record time, keeps believed claims whose window contains the
  valid time and whose scope is compatible, drops a claim when its refinement is also
  present, and ranks the rest.
- `profile(subject)`: one answer per predicate. `history(subject, predicate)`: every claim
  including superseded, rejected and retracted ones.
- `ask(question)`: `retrieval/nl_parser.py` finds the subject (known entity names and
  aliases; first person means `user`), the predicate (registry keywords), a scope ("in
  staging"; for `prefers`, a use: "prefer for backend"), one date, whether it is a
  belief question ("believe", "knew", "thought": the date becomes record time) or a
  history question, and the content words left over. Every path keeps every constraint
  it parsed (v2, item 4):

  | Parsed | Path | `question_type` |
  |---|---|---|
  | subject + predicate | `get` | specific, or context / historical when a scope or date is given |
  | predicate only | `get` for every subject with that predicate | same |
  | subject only, no content words ("Tell me about Rita") | `profile` | profile |
  | anything else | search by content words, limited to the subject, scope and time | search |

  The search keeps only claims whose relevance reaches `RELEVANCE_FLOOR` (0.65).
  Relevance is word coverage: for each content word of the question, the best cosine
  similarity to any word of the claim (subject, predicate and its keywords, value,
  scope), averaged over the question's words. When nothing is found, the response has
  `abstained: true` and an `abstain_reason`; if the embedder raises, the search abstains
  with "Search is unavailable" instead of failing the request. At most
  `SEARCH_CANDIDATES` (50) claims are scored, chosen by a cheap trigram shortlist
  (Decision 60).

**Ranking**

\[ \text{score} = \text{relevance} \times \text{effective confidence} \times \text{context match} \times \text{recency} \]

| Factor | Value |
|---|---|
| relevance | 1.0 for structured lookups; word coverage (above) in the search, never below the floor |
| context match | 1.0 same scope; 0.9 scoped claim for an unscoped question; 0.6 general claim for a scoped question; 0 (excluded) for a different scope |
| recency | 0.5 + 0.5 × 0.5^(age in days / 365), from `valid_from` |

Every answer carries: value, status, validity window, effective and stored confidence,
sources, the supporting statements (`evidence`: source, quote, hedged, extraction method),
open conflicts, rejected challengers, the stale flag with its reason, and `uncertainty`:
the reasons the top answer may be wrong (an open conflict, stale, effective confidence
under 0.70, or only hedged evidence). An empty list means none is known.

## 8. Extraction and embeddings

- `Extractor.extract(text, reference_time) -> list[ExtractedClaim]`.
  `RuleBasedExtractor` is regular expressions over a fixed set of sentence shapes.
  `LLMExtractor` asks a model for JSON and falls back to the rule-based extractor on any
  failure, and for each clause its claims do not cover (Decision 63).
- `ConflictJudge.judge(new, existing) -> CONTRADICTORY | COMPATIBLE | UNSURE`. Used only
  by rule 10.
- `Embedder`: `HashingEmbedder` (words and character trigrams hashed into 512 dimensions)
  is the default. It is used to map unseen predicate names onto registered ones (threshold
  0.72, plus a distinctive-word guard, Decision 36) and for the search fallback. It is
  lexical, not semantic.

## 9. Decisions

Choices made where the specification was open. Each is the simplest option that kept the
behaviour correct.

1. **Naive UTC datetimes and half-open windows** `[from, to)` everywhere. No overlap or
   gap at a boundary.
2. **Integer primary keys.** Simple and readable in the demo; UUIDs matter only for
   distributed writes.
3. **Evidence is its own table.** Corroboration adds a row to `claim_evidence` rather than
   creating a duplicate claim. Confidence is recomputed from those rows.
4. **Stale is a flag, not a status.** A claim can be active and stale at once.
5. **`claim_revisions` is append-only** and is the basis of record-time queries.
6. **`recorded_at` can be set by the caller**, and the clock is injectable. Needed for
   backfills, the demo and deterministic tests.
7. **Separate `edges` and `conflicts` tables.** Edges are the graph; a conflict has its
   own lifecycle (open, resolved, how).
8. **Dependencies are conditions**, not claim-to-claim pointers, so they survive the
   claim they were checked against being superseded.
9. **`exists_from` on entities** gives "temporally impossible" a concrete meaning.
10. **One timeline-insertion algorithm** for SUPERSEDE and RETROACTIVE_INSERT, so arrival
    order cannot change the result.
11. **A bounded retroactive insert splits its predecessor** and creates a continuation
    claim. This is not done when the predecessor is contested or refined.
12. **An explicit end date is cut back** to the start of the next later claim.
13. **Same-source repeats do not corroborate.** Noisy-OR takes the best strength per source.
14. **The contradiction penalty uses the opponent's un-penalised support**, so the result
    does not depend on the order of recomputation.
15. **Decay is measured from the last confirmation**, and only for open-ended claims of
    time-varying predicates.
16. **A slot is subject + predicate + exact scope.** A claim in a different scope always
    coexists, including unscoped next to scoped.
17. **"Same period"** means a timeless predicate or equal `valid_from`. A different value
    at a later time on a time-varying predicate is a change, not a contradiction.
18. **REFINE only when nothing else in the slot conflicts.**
19. **A CONTRADICT claim inherits a closed window** from the claim it contradicts.
20. **Conflicts are not resolved automatically by default**: more sources raise that side's
    confidence, but the conflict stays open until someone resolves it, unless the opt-in
    policy is on (Decision 38). **A rejected claim is never revived**: its status stays
    `rejected`. Its support can be pooled into a new claim (Decision 37).
21. **The losing side of a resolved conflict is `retracted`**, with `retracted_at`, and
    kept.
22. **Unknown predicates are multi-valued and not time-varying**: they can never overwrite.
23. **`Extractor` and `ConflictJudge` are separate interfaces.** Extraction can use a
    model without the model deciding conflicts.
24. **No default LLM model id.** It must be set in the environment.
25. **Dependency checks use the record time of the triggering decision.** A change dated
    in the future is also re-checked by the next ingestion or `POST /dependencies/recheck`
    after its date (Decision 39). Staleness is still not computed per historical window.
26. **Registry names**: `uses_postgres_version` (not a generic database version);
    `uses_node_version` and `born_in` added.
27. **Extra `Action` values** for the audit log: UNPARSED, MARK_STALE, CLEAR_STALE, RESOLVE.
28. **Modules beyond the specified tree**: `core/timeutil.py`, `core/predicates.py`,
    `engine/types.py`, `engine/store.py`, `engine/pipeline.py`, `extraction/entities.py`,
    `retrieval/embeddings.py`, `api/deps.py`, `api/serializers.py`.
29. **App factory, no module-level `app`**, so importing the API never creates a database
    file. Run with `uvicorn memorymesh.api.main:create_app --factory`.
30. **Batch ingest is one transaction.** One invalid item rolls back the batch.
31. **A date-only `as_of_record_time` means the end of that day**, so it includes what was
    learned that day. `as_of_valid_time` means the start of the day.
32. **In a tie, the claim recorded first is listed first** (contested claims have equal
    scores).
33. **`/demo/run` always uses the rule-based extractor** and runs in the demo workspace,
    whose clock is fixed at the scenario's date, so the result is reproducible and
    matches the report. (Until v2 item 1 it reset the only database and fixed the clock
    for every client; now the real workspace and its clock are never touched. See
    `docs/adr/0003-demo-in-its-own-workspace.md`.)
34. **Python 3.12+ and SQLAlchemy 2.0 or 2.1.** Developed on Python 3.14 with SQLAlchemy 2.1.
35. **Entity name keys keep letters of every script.** `name_key` applies NFKC, casefolds,
    drops a leading "the" and keeps only letters and digits, so "server a", "Server-A" and
    "the Server A" are one entity and "東京" gets a usable key. Accents are not folded:
    "Zürich" and "Zurich" stay separate unless declared as aliases, because a false merge
    is worse than a missed one.
36. **Predicate-name matching needs shared distinctive words.** An unseen predicate name is
    mapped onto a registered name or alias only if every non-generic word of that option
    (not "uses", "runs", "has", "version", ...) appears in the new name, and the embedding
    score is at least 0.72. Measured on the hashing embedder, "uses_go_version" scores 0.766
    against `uses_node_version`, higher than the weakest true variant (0.741), so the score
    alone cannot separate them. `tests/test_predicate_matching.py` pins these numbers.
37. **Weak support accumulates through pooling, not revival.** When a statement arrives,
    the pipeline gathers stored claims with the same value, scope and covering window that
    were rejected by `reject_low_credibility` or retracted by the automatic policy, and
    have not been pooled before. Rule 8 judges the noisy-OR of their sources and the new
    one (each source once). If that passes, the new claim gets copies of their evidence
    and `DERIVED_FROM` edges to them; they keep their own status. Claims retracted by a
    person are never pooled: a human decision is final. Pooling requires the window of the
    earlier claim to contain the new start; statements of the same value with later
    starts are not pooled backwards.
38. **Automatic resolution is opt-in and uses a fixed margin.** A lead of 0.15 in
    un-penalised support settles a conflict: three independent sources against one
    usually do, two against one usually do not. Off by default because the margin is
    hand-picked. Policy-retracted claims can be pooled again (Decision 37), which is what
    makes the end state independent of arrival order (tested over every permutation of
    four and five statements). If a side of a conflict is already retracted, the policy
    settles that conflict for the other side.
39. **Future-dated changes are re-checked on the next write.** Every ingestion re-checks
    all dependencies at its record time before it starts; no background scheduler.
40. **One writer at a time.** The API holds a lock from the first read of a slot to the
    commit, for ingestion, resolution, entity upserts, recheck and the demo. Since v2
    item 1 there is one lock per workspace (`Workspace.write_lock`).
    Without it, concurrent requests for a new entity both tried to create it. This does
    not cover several worker processes; run one.
41. **First person is one entity, `user`** (v2, D7). "I", "I'm", "I've", "my" and "me" at
    the start of a clause become the subject `user`. Sources have no speaker field, so
    every first-person statement maps to the same `user` entity whatever the source.
42. **A subject must be a name.** The rule-based extractor takes the words before the
    verb as the subject. If they contain a comma, a pronoun, a verb or conjunction
    ("has", "never", "and"), or a date phrase ("in 2019"), the clause is reported as not
    understood instead of creating an entity such as "Back in 2019 I". The same goes for a
    pronoun value ("joined them") and a team value with a unit word or "within" inside it
    ("Platform team within Engineering").
43. **"Never" does not end a claim.** "Kiran has never worked at Infosys" is a negation,
    so it is never stored. Unlike "no longer", it says the fact never held, so closing a
    matching claim at the statement's date would assert it held until then. When a
    matching claim exists (at any time), rule 1 logs `negation_not_applied` with the
    conflict and changes nothing; with no matching claim it logs "nothing to close".
44. **Retrieval abstains rather than guess** (v2, item 4). A question about a known
    subject that asks for something not stored ("Server A's favourite opera") is
    searched within that subject's claims and abstains below the floor; it no longer
    returns the whole profile. Only a question with no content words gets the profile.
45. **Relevance is word coverage, not whole-text cosine.** With the lexical hashing
    embedder, comparing a one-word question with a long claim description scored the
    true match "bengaluru" at 0.16 and the unrelated "won world cup" at 0.31 on the
    validation set, so no floor separated them. Word-to-word coverage scores true
    matches 1.0 and the unrelated questions at most 0.25 there.
46. **The floor is tuned on a validation set and checked once on a test set.** Both are
    in `eval/` with separate memories; the choice rule (midpoint of the widest band of
    best validation accuracy) was fixed before the sweep. See `eval/README.md`.
47. **"Low confidence" in `uncertainty` reuses `ESTABLISHED_CONFIDENCE` (0.70)** from the
    rule engine instead of a new threshold.
48. **A retracted claim leaves every conflict** (v2, item 5a). When a resolution retracts
    a claim, its other open conflicts are closed at once in favour of their other claim
    (`close_conflict_of_retracted_claim`, one decision log and claim revision each). That
    claim stays contested only if it has other open conflicts, and its timeline is not
    changed: it did not win against anyone. Before this, in a three-way conflict the
    conflict with the retracted claim stayed open, and resolving it in that claim's
    favour made it active next to the winner (two believed values in a one-value slot).
    `resolve_conflict` now also refuses to keep a claim that is already retracted, which
    covers databases written before the change.
49. **A version of any product is understood** (post-hoc after held-out v2). Before,
    only Python, Postgres and Node had version patterns. Now any capitalised name directly
    before a version number is a product: "Gateway upgraded to Nginx 1.25" stores
    `uses_nginx_version = 1.25`. The verbs are the existing ones: runs, uses, is on, is
    running, upgraded/migrated/moved/switched to, "We upgraded X to …", and the negations
    ("no longer runs", "doesn't use … anymore").
    - Python, Postgres and Node keep their own specs. `PRODUCT_ALIASES` only maps other
      spellings (py, pg, postgresql, nodejs), and those are also read in lower case.
    - Any other `uses_<product>_version` gets the same spec from
      `PredicateRegistry.get` (one value at a time, time-varying, version values), so a
      newer version supersedes. It is not added to the registry.
    - `canonical` never sends a version name to the embedder. One product's version is
      never mapped onto another's.
    - A month or a word for a place or a unit (Floor, Sector, Building, Sprint…) before a
      number is not a product.
    - "is no longer on X" without a version is read only for the three known products
      ("is no longer on Payments" is about a team).
    - A switch between two products ("from MySQL 5.7 to Postgres 16") is not understood.
      Before, it stored the second number as the first product's version.
    - The question parser reads "MySQL version" and "version of MySQL".
    - The version continuation now keeps a later clause's own subject ("… and Server H
      runs 5.7" was stored under "Server G Server H").
    - Known limits: product names in lower case or of two words ("Spring Boot") are not
      read, and "has been on X since …" has no pattern. The dev cases (`version_any` in
      `eval/extraction_dev.yaml`) and `tests/test_any_product.py` use the developer's own
      products. Held-out v2 was not re-run; its official score stays 9/30.
50. **A favourite is a preference with a use** (post-hoc after held-out v2). "Rita's
    favourite shell is fish" and "My favourite shell is fish" store `prefers = fish` with
    context `use = shell`, instead of a new attribute `favourite_shell`.
    - A new attribute was unregistered and so multi-valued: a second favourite sat next
      to the first, and it never met "prefers … for …". Now a later favourite for the
      same use supersedes. "Rita prefers Phoenix for backend services" and "Rita's
      favourite backend framework is Rails" share the slot (use `backend`). A trailing
      kind word (language, framework, tool, library, stack) is dropped from the use.
    - A general preference with no use ("Rita prefers tea") is a different scope and
      does not interact with it.
    - The question parser treats "favourite"/"favorite" as the `prefers` keyword and
      reads the use from "favourite <thing>".
    - Other "X's attribute is value" statements keep the generic path. The tests that
      used "favourite colour" as their example of an unknown attribute now use "car
      colour". Two extraction dev labels (`favourite_language`, `favourite_city`) were
      changed to the new predicate as part of this design change, not to match output.
51. **A corroboration keeps the conditions it states** (v2, item 5b). Before, the
    conditions of a statement ("(requires Python <= 3.11)") were attached only when it
    created a claim. When it corroborated an existing claim, they were dropped, so a
    later upgrade to 3.12 did not flag the claim. Now `_add_dependencies` attaches them
    to the corroborated claim too. The corroboration's decision-log reason names them,
    and the claim is evaluated at once (it is flagged immediately if the condition
    already fails). A condition the claim already has is not stored twice. A different
    condition is kept next to the old one, and the claim is flagged if either fails.
52. **Staleness is judged at the time asked about** (v2, item 5d). The stale flag on a
    claim is about the present. Before, a question about an earlier time showed it
    anyway. For example, "Did Server A support legacy-auth-lib in March 2025?" warned
    "the current value is 3.12", because of an upgrade in June.
    - When a question names a valid time and no record time, `get` now re-checks each
      answer's conditions at that time with `DependencyManager.problems_at`. A chain is
      checked at that time too. The warning names the date: "but the value on
      2025-07-01 is 3.12".
    - This only reads. The stored flag, its decision log and its revisions are
      unchanged.
    - A question with no time keeps the stored flag. A record-time question keeps the
      flag as it was recorded then (what the system believed).
    - `history` lists every claim with its current flags, as the full record now.
53. **Each message keeps its own time and ref** (v2, item 5e). A source is found by
    name and reused, which is right for its reliability. Before, `ingest` also used the
    source row's `timestamp` (the first message's) as the default start date and as the
    reference date for relative dates. So a second message from the same feed, sent a
    year later with no date of its own, started at the first message's date: "Rita moved
    to Bengaluru" contradicted Delhi instead of superseding it, and "last month" meant
    the month before the first message.
    - Now the time and ref passed with each call (`SourceInput.timestamp`, `.ref`) are
      used for that message. The ref is stored on each piece of evidence
      (`claim_evidence.source_ref`, a nullable column added to older databases by the
      same step as item 3's columns). It is shown in claim detail and in answer
      evidence.
    - The source row's own `timestamp` and `ref` stay as the first message's; nothing
      reads them any more. A source given as a plain name has no message time and falls
      back to the record time.
54. **A home or office must be a place with a fitting owner** (fixed post-hoc after
    held-out v2; the pattern was not in held-out v2). "The launch moved to March 2027"
    was stored as the launch living in "March 2027", and "The team moved to Sprint 14" as
    an office in "Sprint 14". The residence pattern accepted any name as the place, and
    `_subject_kind` labels anything without a system or org word as a person.
    - `_place_problem` in `rule_based.py` checks every `lives_in` and `office_location`
      the patterns read. A failed check makes the clause "not understood" with a reason.
    - Owner (D5): a home needs a person, meaning the speaker ("user") or a capitalised
      name without a system or org word. An office needs that person, or a team, org or
      system. "the launch", "the meeting" and "the release" are none of these:
      `_clean_subject` leaves them lowercase. A pronoun is left to coreference as before.
    - Value: a date, a month, a year, a quarter (Q1–Q4, H1/H2, FY), a weekday or a bare
      number is not a place. Neither is a unit or plan word followed by a number ("Sprint
      14", "Floor 3", "Sector 62", "Building 7", "Phase 2", "Release 5"). These words
      come from the product rule's `NOT_PRODUCTS` list, now with release, milestone,
      quarter, Q, H and FY added. That addition also fixes two wrong writes from
      Decision 49: "The release moved to Q3" had stored `uses_q_version 3`, and "moved
      to Release 5" had stored `uses_release_version 5`.
    - Trade-off: "Asha moved to Sector 62" and "The office moved to Building 7" are now
      not understood, although they can be real addresses. Losing them visibly is better
      than storing plans and dates as homes. A unit word with no number ("MG Road") and
      a date after the place ("moved to Mumbai in March 2027") still work.
    - A capitalised thing at the start of a sentence ("Launch moved to Pune") still
      looks like a name. This is a known limit.
55. **A named subject that is not in memory gets an abstention** (audit fix 1, from the
    independent V2 audit). Before, "What Python version does Juniperbox run?" answered
    with Quartzbox's version. The parser only recognised subjects already in memory, so
    an unknown name left the subject empty and `ask()` answered for every subject.
    - `find_unknown_subject` looks for a capitalised name in a subject position: after
      an auxiliary ("does Juniperbox run"), before a possessive ("Juniperbox's office"),
      or after a profile or history request ("tell me about", "history of"). Product
      names, months, weekdays, scope words and registry keywords are not names.
    - If that name is neither an entity nor a stored value, `ask()` abstains with "I have
      no memory about Juniperbox." A stored value ("Tell me about Delhi") is searched as
      before. A first-person question ("I", "my") with no `user` entity abstains with "I
      have no memory about you."
    - Only a question with no subject at all ("Which Python versions are in use?") still
      looks at every subject.
56. **A history question keeps its date** (audit fix 2). "Show the history of Quartzbox
    in 2024" listed a version that started in 2026: the parser kept only the start of the
    year, and the history branch ignored dates. The parser now keeps the whole period
    (`valid_period`, half-open), and `history(..., during=)` lists only claims whose
    window overlaps it. With nothing in that period, the answer abstains and names it.
    The full record (rejected and superseded claims included) is still listed when the
    question has no date.
57. **A retry restores the failed call's envelope** (audit fix 3). A failed segment kept
    only its text and source, so a retry of "an unparsed event dated January 2024, in
    staging, from feed ref doc7" stored a general-scope claim starting at the record
    date, with no ref. Now `decision_log.envelope` (a nullable JSON column, added to older
    databases by `init_db`) keeps the call's scope, event time, `valid_to`, message time
    and ref, record time and conditions. `retry_unparsed` restores them unless the caller
    overrides `event_time` or `context`. A statement with no date of its own starts when
    it was first said.
    - **The record time is not restored.** A retry is recorded when the system learns
      the claim (the default, as before; `recorded_at` overrides it). Restoring the first
      record time would make "what did the system believe on T" show a claim it had not
      understood yet. The first record time stays in the envelope and is named in the
      retry's reason: "(first recorded 2026-05-01)".
    - A row logged before this change has no envelope and keeps the old defaults.
58. **Copied evidence keeps every field** (audit fix 4). A resumed continuation (the
    3.10 after a bounded 3.11 insert) and a claim created from pooled support both copy
    evidence. Both paths copied only source, quote, confidence and times, so the resumed
    3.10 lost its ref "release/7" and its extraction method, and a copy of hedged hearsay
    lost its hedged flag (which decides whether a claim counts as hedged). One helper,
    `copy_evidence` in `pipeline.py`, now copies every column except `id` and
    `claim_id`, so a column added later is carried too.
59. **"Where is X based?" reads the slot "X is based in" writes** (audit fix 5). The
    question parser mapped the keyword "based" to `office_location` for everyone, while
    the extractor (D5, ADR 0007) writes `lives_in` for a person. So "Rita is based in
    Delhi" followed by "Where is Rita based?" found nothing. The parser now uses the
    extractor's own person test (`looks_like_person`): for a person, a "based" question
    reads `lives_in`; an explicit "office" keeps `office_location`; teams, orgs and
    systems keep `office_location`. There is no fallback: "Where is Kim based?" for a
    person with only an office abstains rather than answering from the other slot.
60. **Search cost is bounded** (audit fix 6). The search used to embed every word of
    every candidate claim on every request and compare each question word with each
    claim word: about 3,900 pure-Python cosines of 512 numbers at 250 claims, 107 ms
    (`python -m eval.latency`, the audit's method). Three changes:
    - **Word-vector cache.** `embeddings.word_vectors` keeps each word's vector per
      embedder object (a weak-keyed dictionary, emptied when it passes 50,000 words), so
      a search embeds only words it has not seen. `QueryService` shares one default
      `HashingEmbedder`, so the cache outlives each request's `QueryService`.
    - **Shortlist.** With more than `ranking.SEARCH_CANDIDATES` (50) candidates, only the
      50 with the best cheap score are scored: for each question word, the best overlap
      of character trigrams with a claim word, summed. Equal scores are common (claims of
      the same shape), so ties go to the cheap terms of the final ranking (stored
      confidence × scope match × recency), then claim id. Without that tie-break, "Which
      servers do we have?" over 60 servers answered with Servers 50, 49, 48 instead of
      60, 59, 58. The others get relevance 0, so the 0.65 floor is unchanged.
    - **Pair memo.** Within one search, each (question word, claim word) pair is compared
      once; most claim words ("server", "python", "version") repeat across claims.

    Result at 25 / 100 / 250 claims: 11.4 / 42.8 / 106.7 ms before, 3.3 / 6.2 / 9.0 ms
    after; validation stays 33/33. On a scratch memory of 276 claims, 112 searches gave
    the same answers with the cap as with no cap. The trade-off: the shortlist is lexical
    (trigrams), so with real embeddings a claim related only in meaning could be left out
    when there are more than 50 candidates. The cap of 50 is a cost limit, not tuned.
61. **A record-time query uses the last revision written** (audit fix 7). For "what did
    we believe at T", each claim's state is its last revision with `recorded_at <= T`.
    "Last" used to mean the latest supplied `recorded_at`. A backdated import breaks
    that: write 3.10 (from 1 January, recorded 1 March), then 3.12 (from and recorded
    1 February). The supersede appends 3.10's "superseded" revision stamped 1 February,
    earlier than its "active" revision stamped 1 March, so at 1 April both 3.10 and 3.12
    came back active. Now "last" means insert order (revision id): the newest snapshot
    already includes every earlier write. Known limit: snapshots are cumulative, so a
    backdated write's snapshot also carries the effect of writes recorded after T. With
    A (3.10 from 1 Jan, recorded 1 Mar), B (3.12 from 15 Apr, recorded 1 May) and then
    C (3.11 from 1 Feb, recorded 1 Feb), the 1 April belief is 3.11, correct, but shown
    as superseded and ending 15 April, which only B (after the cutoff) said. Replaying
    writes in record order would be exact; imports in record order avoid both effects.
62. **Staleness at a past time uses only what was known by the record cutoff** (audit
    fix 8). Decision 52 re-checked conditions at the valid time asked about, but only
    when no record time was given, because the check read today's base claims. With a
    cutoff, the answer kept the flag stored at write time, which is about "now" then:
    the library in March, as known in July, was "stale because the current value is
    3.12", though Server A ran 3.10 in March. Now `problems_at(claim, at, known_by=T)`
    also runs with a cutoff. It ignores conditions recorded after T, takes each base
    claim recorded by T as it was then (its revision, by the same rule as Decision 61:
    `store.revision_as_of`), and follows chains the same way. It still only reads. A
    question with a record time but no valid time keeps the flag as recorded then.
63. **A clause the model skipped is never counted as understood** (audit fix 9). The
    LLM extractor used to return the whole input as one segment whenever the model
    returned any claim. A reply that covered "Tern uses Python 3.12." but skipped "Ada
    lives in Bern." was logged as one understood segment, extraction "complete", with
    no trace of Ada. Now the model still reads the whole text once (so it can resolve
    "she" across sentences), and the rule-based splitter cuts the text into clauses.
    Each model claim goes to the first clause that names its value, else its subject,
    else the first clause. A clause with no model claim keeps the rule-based result
    for it: claims labelled `fallback`, or "not understood" with a retry row, which
    makes the input `partial`. Limits: coverage is per clause, so a clause with two
    facts counts as covered if the model returned one of them. A claim that names
    nothing in the text goes to the first clause. Tested with scripted model replies
    only; the live model path has still never run.
