# ADR 0007: For a person, "based in" means home; a home or office must be a place

- **Status:** Accepted (v2 decision D5, item 3; place check added post-hoc as ARCHITECTURE
  Decision 54, commit `9c59647`)
- **Where:** `memorymesh/extraction/rule_based.py` (`RESIDENCE_RE`, `_place_problem`)

## Context

- Before v2, "Rita is based in Delhi" was stored as an office location. "Rita has moved
  to Bengaluru" was not understood. So the two never met in one slot, and Delhi stayed
  current.
- After v2 widened the residence patterns, a second problem appeared. "The launch moved
  to March 2027" was stored as the launch living in "March 2027". "The team moved to
  Sprint 14" was stored as an office.

## Decision

- **Predicate (D5):** for a person, "lives in", "based in", "moved to", "shifted to" and
  "staying in" all mean `lives_in`. `office_location` is used for:
  - org, team and system subjects;
  - a person's explicit office ("Kim has relocated to our Munich office").
- **Owner (Decision 54):**
  - A home needs a person: the speaker (`user`) or a capitalised name with no system or
    org word.
  - An office needs a person, team, org or system.
  - "the launch", "the meeting" and "the release" are none of these, so the clause is
    reported as not understood.
- **Value (Decision 54):** none of these is a place, so none is stored as one:
  - a date, month or year;
  - a quarter (Q1–Q4, H1/H2, FY), a weekday or a bare number;
  - a unit or plan word followed by a number ("Sprint 14", "Floor 3", "Phase 2",
    "Release 5").

  The unit words are the product rule's `NOT_PRODUCTS` list, so one list serves both.

## Consequences

- "Rita is based in Delhi" and "Maybe Rita has moved to Bengaluru" land in the same slot.
- One decision benchmark label changed meaning: "Hank is based in Paris" was labelled
  CORROBORATE of an office. It is now a new home (ADD), so core is 59/60. The label was
  **not** edited.
- **Trade-off:** "Asha moved to Sector 62" and "The office moved to Building 7" are now
  not understood, although they can be real addresses. A visible miss is preferred to
  storing plans and dates as homes.
- A capitalised thing at the start of a sentence ("Launch moved to Pune") still looks
  like a name.

## Alternatives considered

- **Keep "based in" as office for everyone:** home and office facts about a person
  would never meet, and the first review's residence examples would stay broken.
- **A gazetteer of real places:** a new data dependency, and it would still miss small
  places.
