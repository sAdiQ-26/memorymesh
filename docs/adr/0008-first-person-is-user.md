# ADR 0008: First person is one entity, `user`

- **Status:** Accepted (v2 decision D7, item 3 follow-up, commit `bf9e9e3`; ARCHITECTURE
  Decision 41)
- **Where:** `memorymesh/extraction/rule_based.py` (`FIRST_PERSON_RE`, `_first_person`),
  `retrieval/nl_parser.py`

## Context

An agent's memory is mostly about the person talking to it: "I live in Pune", "my office
is in Kochi". In held-out v1, 15 of the 30 items used first person. The extractor either
did not understand them or created entities such as "I".

## Decision

- "I", "I'm", "I've", "I'd", "my" and "me" at the start of a clause become the subject
  `user`. Base-form verbs are turned into third person ("I live in" becomes
  "user lives in").
- Sources have no speaker field, so every first-person statement maps to the same `user`
  entity, whatever the source.
- Questions in first person ("Where do I live?") map to `user` when that entity exists.
  This question change was made **after** the single run of the retrieval test set. The
  test memory has no `user` entity, so it cannot have changed that result.

## Consequences

- First-person facts are stored and supersede each other like any other facts. In
  held-out v2, items 1, 21, 22 and 25 pass through this path.
- **Known limit:** with several speakers, their facts merge into one `user`. A speaker
  field on sources is listed as future work.

## Alternatives considered

- **One entity per source** ("user@chat"): wrong when the same person writes through two
  channels, and it needs a speaker model the sources do not have.
- **Ignore first person:** loses most of what an agent is told.
