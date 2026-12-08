# ADR 0010: Retrieval abstains; relevance is word coverage with a tuned floor

- **Status:** Accepted (v2 item 4, commit `cc0d819`; ARCHITECTURE Decisions 44, 45, 46)
- **Where:** `memorymesh/retrieval/query.py` (`ask`, `_search`, `_relevance`),
  `retrieval/ranking.py` (`RELEVANCE_FLOOR = 0.65`), `eval/questions_*.yaml`

## Context

The first internal review found three ways retrieval answered when it should not:
- "What is Server A's favourite opera?" returned the library and the Python version;
- "Which version in 2024?" dropped the 2024 and returned current values;
- a World Cup question returned Server A facts.

When no subject was named, `ask()` dropped the parsed attribute, date and scope. Search
had no relevance floor, and an embedder failure crashed the request (HTTP 500).

## Decision

1. **Keep every constraint.** Subject, attribute, scope, preference use and date are
   applied on every path.
2. **Abstain with a reason** when nothing in memory answers:
   - an unknown subject or attribute;
   - no claim at the time asked about;
   - no search result above the floor;
   - an embedder failure.
3. **Relevance is word coverage**, not whole-text cosine. For each content word of the
   question, take the best similarity to any word of the claim (subject, attribute and
   its keywords, value, scope), then average over the question's words.
   - With whole-text cosine and the lexical hashing embedder, the true match for "Who is
     in Bengaluru?" scored 0.16 and the unrelated "Who won the World Cup?" scored 0.31.
     No floor could separate them; the best validation score was 32/33.
   - With word coverage, true matches score 1.0 and the unrelated questions at most 0.25.
4. **The floor was tuned on a validation set and checked once on a test set.** Both sets
   were written before the code. The choice rule was fixed before the sweep: the
   midpoint of the widest band of floors with the best validation accuracy. Every floor
   from 0.30 to 1.00 gave 33/33, so the floor is **0.65**.

## Consequences

- Validation went from 25/33 (8 wrong answers) to 33/33. The test set, run once, gave
  33/33 with 0 wrong answers.
- **Read these numbers with care.** The same author wrote both question sets, the system
  and the labels. Only 8 validation questions use the search path, so the floor is
  bounded from below (above about 0.25) and hardly at all from above.
- Known gaps:
  - a question that matches only through a synonym abstains;
  - a history question with no subject abstains;
  - "Where does Rita work?" maps to the team, not the employer.
- With real embeddings, the floor must be measured again.

## Alternatives considered

- **Keep cosine and pick the best floor:** at most 32/33 on validation, with a true match
  below an unrelated one.
- **An LLM decides whether to answer:** not reproducible, and no key was available to
  measure it.
