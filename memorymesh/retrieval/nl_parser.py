"""Rule-based parser: a natural-language question -> a structured query.

It recognises:
- the subject, by matching known entity names and aliases in the question; a question in
  the first person ("Where do I live?") is about the entity "user", as statements are
- a name in a subject position that is not in memory ("What does Juniperbox run?",
  "Juniperbox's office"), so the caller can abstain instead of answering for everyone
- the predicate, by registry keywords (longest keyword wins), or a product's version
  ("MySQL version", Decision 49)
- a context scope ("in staging"), and for preferences a use ("prefer for backend",
  "favourite shell", Decision 50)
- one date, as valid time ("as of March 2025") or, with a belief verb, as
  record time ("what did the system believe on May 1")
- history questions ("history", "timeline", "over time")

- the content words: what is left once question words, the subject, the date and the
  scope are taken out ("blood type" in "What is Server B's blood type?").
  A question about a known subject with no content words asks for its profile.

It does not understand arbitrary language. Anything it cannot place is left
as None and the caller falls back to a wider lookup, which may abstain.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from memorymesh.core.predicates import (
    PRODUCT_ALIASES, REGISTRY, PredicateRegistry, version_predicate,
)
from memorymesh.core.timeutil import DATE_EXPR_RE, MONTHS, parse_date_expr
from memorymesh.extraction.rule_based import (
    ENVIRONMENTS, USER, favourite_use, looks_like_person, use_context,
)

HISTORY_RE = re.compile(
    r"\b(history|timeline|over\s+time|changes?|changed|evolution|evolved|all\s+versions)\b", re.I)
BELIEF_RE = re.compile(
    r"\b(believe[ds]?|knew|thought|aware|on\s+record"
    r"|did\s+(?:we|you|it|the\s+system)\s+(?:know|think))\b", re.I)
DATE_RE = re.compile(
    rf"\b(?:as\s+of|back\s+in|in|on|during|at|by|around)\s+(?P<date>{DATE_EXPR_RE})", re.I)
ENV_RE = re.compile(
    r"\b(?:in|on|for)\s+(?:the\s+)?(?P<env>staging|stage|production|prod|development|dev|test|qa)\b",
    re.I)
REGION_RE = re.compile(r"\bin\s+the\s+(?P<region>[A-Za-z-]+)\s+region\b", re.I)
# "MySQL version", "version of MySQL": the version of a product with no spec of its own
# (Decision 49). Products with a spec (Python, Postgres, Node) are found by their keywords.
_PRODUCT_WORD = r"(?P<prod>[A-Za-z][A-Za-z.-]*[A-Za-z])"
PRODUCT_VERSION_RES = (
    re.compile(rf"\bversions?\s+of\s+{_PRODUCT_WORD}", re.I),
    re.compile(rf"\b{_PRODUCT_WORD}\s+versions?\b", re.I),
)
FIRST_PERSON_RE = re.compile(r"\b(?:i|me|my|mine|myself)\b", re.I)
# The speaker as the subject ("Where do I live?", "my office"); "me" is left out because
# "tell me about X" is about X.
SPEAKER_RE = re.compile(r"\b(?:i|my|mine|myself)\b", re.I)
# A name in a subject position (audit fix 1): after an auxiliary ("does Juniperbox run"),
# before a possessive ("Juniperbox's office"), or after a profile or history request
# ("tell me about Juniperbox", "history of Juniperbox"). "Anything about Delhi?" is a
# search, not a subject. A name is capitalised words, digits allowed after the first
# ("Server A", "Host 7").
_NAME = r"(?P<name>[A-Z][\w.-]*(?:\s+[A-Z0-9][\w.-]*)*)"
NAMED_SUBJECT_RES = (
    re.compile(rf"\b(?i:does|do|did|is|was|are|were|has|have|had)\s+(?:(?i:the)\s+)?{_NAME}"),
    re.compile(rf"{_NAME}(?:'s|’s)(?!\w)"),
    re.compile(r"\b(?i:tell\s+me|know|everything|summary|summari[sz]e|profile|overview"
               r"|details|info|information|history|timeline|changes)\s+(?i:about|of|for|on)"
               rf"\s+(?:(?i:the)\s+)?{_NAME}"),
)
# "Where is Rita based?" asks where Rita lives, as "Rita is based in Delhi" says (D5,
# ADR 0007); an explicit "office" keeps the office (audit fix 5).
BASED_RE = re.compile(r"\bbased\b", re.I)
OFFICE_WORD_RE = re.compile(r"\boffices?\b", re.I)
WEEKDAYS = frozenset({"monday", "tuesday", "wednesday", "thursday", "friday", "saturday",
                      "sunday"})
# "What does Rita prefer for backend work?": the use a preference is for, at the end.
# "my favourite editor": the use of a preference (Decision 50)
FAVOURITE_Q_RE = re.compile(r"\bfavou?rite\s+(?P<thing>[A-Za-z]+(?:\s+[A-Za-z]+)?)", re.I)
USE_RE = re.compile(r"\bfor\s+(?P<use>[A-Za-z][\w-]*(?:\s+[A-Za-z][\w-]*){0,2})\s*[?.!]*\s*$")
# Words that say nothing about what is asked: question words, auxiliaries, and the
# words of a profile request ("tell me about", "what do you know about", "summary of").
STOP_WORDS = frozenset("""
a an the of for to in on at by about with from and or is are was were be been being am
do does did has have had what which who whom whose where when why how me my we our you
your us i it its tell give show know knew there any anything something everything all
now currently today please summary summarise summarize overview profile details detail
info information describe can could would should will s use uses used using run runs
running ran""".split())


@dataclass
class ParsedQuery:
    question: str
    subject: str | None = None
    predicate: str | None = None
    context: dict[str, str] = field(default_factory=dict)
    as_of_valid_time: datetime | None = None
    as_of_record_time: datetime | None = None
    mode: str = "current"  # current | history
    content_words: list[str] = field(default_factory=list)
    # A name in a subject position that matched nothing in memory, or "you" for a
    # first-person question when memory has no "user". The caller abstains.
    unknown_subject: str | None = None
    # The whole period of a valid-time date, [start, end): "in 2024" is all of 2024. A
    # history question keeps only claims whose window overlaps it (audit fix 2).
    valid_period: tuple[datetime, datetime] | None = None


def _words(text: str) -> str:
    """Lower-case words separated by single spaces, padded for whole-word matching."""
    return " " + " ".join(re.findall(r"[^\W_]+", text.casefold())) + " "


def find_subject(question: str, entity_names: dict[str, list[str]]) -> str | None:
    """Canonical name of the entity mentioned in the question; the longest match wins."""
    haystack = _words(question)
    best: tuple[int, str] | None = None
    for canonical, names in entity_names.items():
        for name in [canonical, *names]:
            needle = _words(name)
            if len(needle) > 2 and needle in haystack:
                if best is None or len(needle) > best[0]:
                    best = (len(needle), canonical)
    return best[1] if best else None


def find_unknown_subject(question: str, registry: PredicateRegistry = REGISTRY) -> str | None:
    """A name in a subject position, or None. Product names, months, weekdays, scope words
    and question words are not names ("version of Python", "Is Python 3.12 ...")."""
    not_names = (STOP_WORDS | WEEKDAYS | frozenset(MONTHS) | frozenset(ENVIRONMENTS)
                 | frozenset(PRODUCT_ALIASES) | frozenset(PRODUCT_ALIASES.values())
                 | {w for spec in registry.specs() for k in spec.keywords
                    for w in k.casefold().split()})
    for pattern in NAMED_SUBJECT_RES:
        for match in pattern.finditer(question):
            name = match["name"].strip(" .")
            if name and name.split()[0].casefold() not in not_names:
                return name
    return None


def content_words(question: str, removed_spans: list[tuple[int, int]],
                  subject_names: list[str]) -> list[str]:
    """Words of the question that say what is asked, in order, without repeats."""
    kept, last = [], 0
    for start, end in sorted(removed_spans):
        kept.append(question[last:start])
        last = max(last, end)
    kept.append(question[last:])
    names = set(_words(" ".join(subject_names)).split())
    words = []
    for word in _words(" ".join(kept)).split():
        if word not in STOP_WORDS and word not in names and word not in words:
            words.append(word)
    return words


def find_predicate(question: str, registry: PredicateRegistry = REGISTRY) -> str | None:
    haystack = _words(question)
    best: tuple[int, str] | None = None
    for spec in registry.specs():
        for keyword in spec.keywords:
            needle = _words(keyword)
            if needle in haystack and (best is None or len(needle) > best[0]):
                best = (len(needle), spec.name)
    if best:
        return best[1]
    for pattern in PRODUCT_VERSION_RES:
        for match in pattern.finditer(question):
            if match["prod"].lower() not in STOP_WORDS:
                return version_predicate(match["prod"])
    return None


def parse_question(
    question: str,
    entity_names: dict[str, list[str]],
    reference: datetime,
    registry: PredicateRegistry = REGISTRY,
) -> ParsedQuery:
    """`entity_names` maps canonical name -> aliases. `reference` supplies missing years."""
    parsed = ParsedQuery(question=question)
    parsed.subject = find_subject(question, entity_names)
    if parsed.subject is None and USER in entity_names and FIRST_PERSON_RE.search(question):
        parsed.subject = USER
    if parsed.subject is None:
        parsed.unknown_subject = ("you" if SPEAKER_RE.search(question)
                                  else find_unknown_subject(question, registry))
    parsed.predicate = find_predicate(question, registry)
    if (parsed.predicate == "office_location" and parsed.subject
            and BASED_RE.search(question) and not OFFICE_WORD_RE.search(question)
            and looks_like_person(parsed.subject)):
        parsed.predicate = "lives_in"

    removed: list[tuple[int, int]] = []
    env = ENV_RE.search(question)
    if env:
        parsed.context["environment"] = ENVIRONMENTS[env["env"].lower()]
        removed.append(env.span())
    region = REGION_RE.search(question)
    if region:
        parsed.context["region"] = region["region"].lower()
        removed.append(region.span())
    use = USE_RE.search(question) if parsed.predicate == "prefers" else None
    if use:
        parsed.context.update(use_context(use["use"]))
        removed.append(use.span())
    favourite = FAVOURITE_Q_RE.search(question) if parsed.predicate == "prefers" else None
    if favourite and not use:
        thing = [w for w in favourite["thing"].split() if w.lower() not in STOP_WORDS]
        parsed.context.update(favourite_use(" ".join(thing)))

    date = DATE_RE.search(question)
    if date:
        removed.append(date.span())
        span = parse_date_expr(date["date"], reference)
        if span is not None:
            if BELIEF_RE.search(question):
                # "believed on May 1" includes everything learned during that day.
                parsed.as_of_record_time = span.end - timedelta(seconds=1)
            else:
                parsed.as_of_valid_time = span.start
                parsed.valid_period = (span.start, span.end)

    if HISTORY_RE.search(question):
        parsed.mode = "history"
    subject_names = [parsed.subject, *entity_names.get(parsed.subject, [])] \
        if parsed.subject else []
    parsed.content_words = content_words(question, removed, subject_names)
    return parsed
