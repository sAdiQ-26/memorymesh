# Ten interview questions, with answers

Short answers to give out loud, each followed by where to point in the code. The numbers
are the ones in `docs/FINAL_REPORT.md`; do not round them up.

## 1. Why do rules make the decision and not an LLM?

**Answer.** The decision changes what the system believes, so it must be reproducible
and explainable. There are 14 pure rule functions in a fixed order, and the first one
that fires wins. Its name and a reason go into the decision log. The same input always
gives the same decision, and each rule has tests for when it fires and when it does not.

An LLM is allowed in two places only, both behind interfaces:
- turning text into claims;
- breaking a tie on a same-period contradiction.

Even there it cannot write to the database.

**Point to:** `memorymesh/engine/rules.py` (`RULES`), `docs/adr/0001`.

## 2. What does "bitemporal" mean here, and how do you answer "what did the system believe on May 1"?

**Answer.** Every claim has two times:
- **valid time**: when the fact held in the world, as a half-open window
  `[valid_from, valid_to)`;
- **record time**: when the system learned it.

Nothing is deleted. Every change to a claim's window, status, confidence or stale flag
appends a row to `claim_revisions`. A record-time query rebuilds each claim from its
revisions up to that date.

So "as of March" means 3.10. "Known on May 1" also means 3.10 and still current, because
the late April log had not arrived yet.

**Point to:** `core/models.py` (`Claim`, `ClaimRevision`), `retrieval/query.py` (`get`),
`docs/adr/0002`.

## 3. A fact arrives late. How do you insert it into the past, and why doesn't arrival order matter?

**Answer.** `plan_insertion` is pure arithmetic over one slot's believed claims:
- The claim that contains the new start is clipped there.
- The new claim ends at its own end, or at the next later claim.
- If it is bounded and ends early, the predecessor resumes after it.

So "briefly ran 3.11 in April", learned in July, turns 3.10 → 3.12 into 3.10, 3.11, 3.10,
3.12. Supersede and retroactive insert are the same operation. A permutation test runs
all orderings of the statements and checks that the final timeline is the same.

The honest exception: a negation that arrives before its fact has nothing to close.

**Point to:** `engine/temporal.py`, `tests/test_conflict_engine.py` (permutation test),
ARCHITECTURE §4.

## 4. Two sources disagree. When do you supersede, contradict or reject?

**Answer.** It depends on time and credibility, in this rule order:
- A weak source against an established claim is **rejected**. That means the claim has
  confidence ≥ 0.7 and the new statement's strength is under half of it. The rejected
  claim is kept, with the reason, and enough independent weak sources can pool their
  support.
- A **hedged** statement against a firmer claim is **contradicted** (disputed), never
  superseding it. This is decided on the hedge flag, not a threshold.
- Different values for the **same period** with no clear winner: **contradict**. Both are
  kept and penalised until someone resolves it.
- A different value at a **later time**: **supersede**. At an earlier time: **retroactive
  insert**.

**Point to:** `rules.py` rules 8, 9, 10, 12; ARCHITECTURE §3; `docs/adr/0009`.

## 5. How is confidence computed?

**Answer.**
- A statement's strength is source reliability × extraction confidence. For example, a
  log is 0.9 and a clean pattern match is 0.95.
- Independent sources combine with noisy-OR: 1 − ∏(1 − sᵢ). Repeating the same source
  adds evidence but no confidence.
- Each open conflict multiplies confidence by (1 − 0.5 × the opponent's support).
- Stored confidence is always recomputed from that, never incremented.
- Time decay (half-life per predicate) is applied only when reading, and never written
  back.

The thresholds are hand-picked, not calibrated. I would say that before being asked.

**Point to:** `engine/confidence.py`, ARCHITECTURE §5 (worked numbers from the demo).

## 6. Why does "no longer" close a claim but "never" doesn't?

**Answer.** Neither is ever stored as a fact. "No longer" says the fact held until now,
so the matching claim is closed at the statement's date (END). "Never" says it never
held. Closing the claim at that date would write a timeline saying it held until today,
which is the opposite of what was said. So "never" is logged as `negation_not_applied`
and changes nothing.

The cost is that the disagreement is only in the log, not a visible conflict. The right
fix is stored negative claims, which I list as future work. This was a deliberate choice
over the literal "close it" rule.

**Point to:** `rules.py` (`end_negated_claim`), ARCHITECTURE Decision 43, `docs/adr/0006`.

## 7. How does retrieval know when to say "I don't know"?

**Answer.** It keeps every constraint of the question: subject, attribute, scope,
preference use and date. It abstains, with a reason, when:
- the subject or attribute is unknown;
- nothing held at that time;
- for a word search, nothing reaches a relevance floor.

Relevance is word coverage. Each question word is matched to its best word in the claim,
then averaged. With whole-text cosine, a true match scored 0.16 and an unrelated question
0.31, so no floor could separate them.

The floor of 0.65 was tuned on a validation set by a rule fixed before the sweep, then
checked once on a test set. Both gave 33/33. But I wrote both sets, and only 8
validation questions use the search path, so the floor is barely constrained from above.

**Point to:** `retrieval/query.py` (`ask`, `_relevance`), `retrieval/ranking.py`,
`docs/adr/0010`.

## 8. Your held-out score is 9 out of 30. Why should anyone trust this system?

**Answer.** Because the number is real and the failures are safe.
- I wrote both held-out sets myself, independently of the coding agent that wrote the
  rules. I kept them out of the repository and never tuned on them. Each was run once,
  graded by hand, and committed with the raw output. They are the only measures whose
  labels were not written alongside the rules.
- v1 stored 6 false claims. v2 stored 0 false claims and gave 0 wrong answers. Almost
  every miss was a visible "not understood" that can be retried.
- The engine is not the problem. The rule-based extractor has no pattern for wording such
  as "settled in" or "has been with".
- The other benchmarks score higher (59/60 core), but their labels were written in the
  same development process as the rules, so I say plainly that they are not independent.
- I fixed some held-out causes afterwards, labelled them post-hoc, and did not re-score
  them. The next step is measuring the LLM extractor on a set written by someone else.

**Point to:** `eval/heldout_v2_results.md`, `docs/adr/0011`, `docs/adr/0012`.

## 9. How would this scale, and what would you build next?

**Answer.** Today it is SQLite in one process. It has an in-process write lock per
workspace and several full scans: the decision log, alias lookup, a full graph rebuild,
and a re-check of every dependency on every ingest. That is fine at demo size. The
second audit measured a search at 108.63 ms for 250 claims. I cached word vectors and
capped scoring at a 50-claim trigram shortlist: 9.0 ms now (`python -m eval.latency`).

Next, in order:
1. Measure the LLM extractor, which addresses the real weakness.
2. Move to Postgres with pgvector, add indexes for the scans, and use migrations.
3. Real embeddings, then re-measure the 0.72 matching threshold and the relevance floor.
4. A speaker field, so "I" is not one shared user.
5. Stored negative claims, so order independence covers negations too.

**Point to:** `docs/dev/HANDOFF.md` (limitations 18–22, next steps).

## 10. How much of this did you write, and how much did an AI write?

*Owner: this answer describes your own role. Check every line is true for you, and change it if not, before you use it.*

**Answer.** The code, tests and docs were written with AI coding agents under my
direction: Claude in Cursor for the base version, then Claude Code. The README says so.
My part:
- the problem framing and the design decisions (each is in `docs/adr/`);
- approving or rejecting each proposed change;
- writing both held-out sets;
- setting the rules the work had to follow: one commit per item, tests always green, no
  deleted tests, no invented numbers, post-hoc fixes labelled.

An independent evaluation by Codex scored the first version 70/100, and I used its
findings to plan the fixes. I can walk through any rule, formula or test in this
repository and explain why it is there.

**Point to:** README "Tools and third-party technology", `docs/FINAL_REPORT.md` §6 and §8.
