# Architecture decision records

Short records of the decisions that shape MemoryMesh. Each says what was decided, why,
what it costs, and what else was considered. Each also links to the numbered decision in
`ARCHITECTURE.md` §9, which stays the complete list (63 entries). "Invariants" refers to
the list in `ARCHITECTURE.md` §1.

| ADR | Decision | ARCHITECTURE |
|---|---|---|
| [0001](0001-rules-decide-not-the-model.md) | The rules decide, not a model | invariants 5, 9 |
| [0002](0002-bitemporal-claims-never-deleted.md) | Bitemporal claims that are never deleted | invariants 1–3, 8 |
| [0003](0003-demo-in-its-own-workspace.md) | The demo runs in its own in-memory workspace (D1) | 33, 40 |
| [0004](0004-every-segment-gets-an-outcome.md) | Every input segment gets an outcome (D2) | item 2 |
| [0005](0005-negation-ends-a-claim.md) | A negation ends the claim it denies (D4) | rule 1 |
| [0006](0006-never-is-logged-not-applied.md) | "Never" is logged, not applied | 43 |
| [0007](0007-based-in-means-home-for-a-person.md) | For a person, "based in" means home; a home or office must be a place (D5) | 54 |
| [0008](0008-first-person-is-user.md) | First person is one entity, `user` (D7) | 41 |
| [0009](0009-hedged-claims-dispute-never-replace.md) | A hedged statement can dispute a firm claim but never replace it | rule 9 |
| [0010](0010-abstain-and-word-coverage-relevance.md) | Retrieval abstains; relevance is word coverage with a tuned floor | 44, 45, 46 |
| [0011](0011-not-understood-beats-a-wrong-write.md) | "Not understood" is better than a wrong write | 42, 49, 50, 54 |
| [0012](0012-held-out-sets-run-once.md) | Held-out sets are run once; later fixes are labelled post-hoc | D6 |
| [0013](0013-staleness-at-the-time-asked.md) | Staleness is judged at the time asked about | 52 |

"D1" to "D7" are the design decisions the owner approved at the start of the v2 sprint
(7 December 2026). "Item" numbers are the v2 sprint items (`git log main..memorymesh-v2`).
