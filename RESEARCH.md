# MemoryMesh — research notes (M0)

Sources: the system notes come from a web search of each project's docs, paper or source on 5 December 2026. The concept notes (bitemporal modelling, AGM, truth maintenance, noisy-OR) are from my own knowledge, not searched.

## Existing systems

**Zep / Graphiti** (bitemporal knowledge graph; facts are edges)
- Adopt: four timestamps per fact, `valid_at`/`invalid_at` for world time and `created_at`/`expired_at` for system time. Facts are never deleted. The final timeline is the same whatever order facts arrive in.
- Avoid: an LLM alone decides what counts as a contradiction, and the later fact always wins. There is no source reliability, no "contested" state and no rejection.
- MemoryMesh differs: an explicit ordered rule engine decides, the LLM is only a tie-breaker, and every decision is logged with its rule name.

**Mem0** (vector memory with an optional graph)
- Adopt: a small, named set of operations per incoming fact (theirs: ADD, UPDATE, DELETE, NOOP), chosen after retrieving similar existing memories.
- Avoid: UPDATE overwrites and DELETE removes, so history is lost. Their graph layer only moved from hard delete to a soft `valid = false` flag in March 2026.
- MemoryMesh differs: richer outcomes (supersede, refine, coexist, contest, reject), all non-destructive, with validity windows rather than a boolean.

**Letta / MemGPT** (agent-edited memory blocks plus archival store)
- Adopt: the idea that a small "current truth" view should be cheap to read, separate from the full history.
- Avoid: free-text blocks rewritten by the agent, and an append-only archival store where contradictory entries simply coexist until the agent notices.
- MemoryMesh differs: structured claims, and conflicts handled at write time rather than left to read time.

**LangMem** (LLM memory manager over a store)
- Adopt: typed memory schemas, and deletes switched off by default.
- Avoid: reconciliation is a prompt; the result is not reproducible or auditable.
- MemoryMesh differs: deterministic by default and testable offline.

**Cognee** (graph plus vector pipeline)
- Adopt: first-class conflict records, facts marked current / superseded / conflicting, a manual resolve call that keeps the rejected fact as evidence, and dates taken from the source's effective date rather than ingestion time.
- Avoid: conflict review needs an LLM and runs as a batch pass after ingestion; ordering is by date only.
- MemoryMesh differs: conflict handling is inline at ingestion, weighs source reliability and corroboration, scopes by context, and propagates to dependent claims.

## Concepts

**Bitemporal modelling** (valid time vs transaction time)
- Adopt: half-open intervals `[from, to)`, UTC everywhere, and append-only history so "what did we believe on date X" can be answered exactly.
- Avoid: editing a validity window in place with no record of its earlier value; that silently breaks record-time queries.

**Belief revision (AGM: expansion, revision, contraction)**
- Adopt: the three operations as the vocabulary. Adding a compatible claim is expansion; supersession is revision; retraction is contraction. Change as little as needed to restore consistency.
- Avoid: assuming the newest information always wins. AGM's priority to new input is exactly what a low-reliability source should not get.

**Truth maintenance systems** (dependency-directed retraction)
- Adopt: each derived claim records its justification; when a justification stops holding, the derived claim is flagged rather than deleted.
- Avoid: flagging on any change. A dependency should record the condition it needs (for example Python ≤ 3.11), so only a change that breaks the condition makes the claim stale.

**Source reliability and noisy-OR**
- Adopt: confidence = 1 − ∏(1 − sᵢ) over independent supporting sources, where sᵢ = reliability × extraction confidence.
- Avoid: counting the same source twice. Noisy-OR assumes independence, so repeats from one source must not raise confidence.

## Where MemoryMesh sits

No system reviewed combines all of: a deterministic audited rule engine, reliability-weighted rejection, an explicit contested state, context scoping, condition-based dependency staleness, and queries on both time axes. That combination is the project's claim to originality; the individual ideas are established.
