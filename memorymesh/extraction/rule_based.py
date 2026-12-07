"""Deterministic, pattern-based extractor. Needs no API key.

For each sentence:
1. Split it into clauses at ";", "but" and "and" when what follows is a clause of its
   own ("Priya lives in Delhi and works at Paytm"). A later clause with no subject of
   its own, or with a pronoun ("...; she now works at Equinor"), takes the subject of
   the clause before it. Each clause is one segment.
2. Read markers off each clause, leaving a plain present-tense core:
   - hedges ("maybe", "I think", "probably", "might be"): hedged, lower confidence;
   - negation ("no longer", "doesn't", "not ... anymore", "stopped", "left", "never"):
     negated; "never" also says the fact never held at all;
   - past ("previously", "used to", "lived", "worked"): the fact had ended by the
     date of the statement;
   - side information: dependency conditions ("(requires Python <= 3.11)"), dates
     ("in April 2025", "last month", "three weeks ago") and scopes ("in staging").
   - first person ("I", "I'm", "I've", "my", "me") at the start of a clause: the subject
     is the single entity "user".
3. Match the core against an ordered list of patterns, grouped by kind of fact:
   versions, libraries, residence and offices, employment, preferences, teams,
   languages, birthplace, and "X's attribute is value".

The patterns are written per kind of fact and family of verbs, not per example
sentence. A clause yields no claims when it matches none of them, when its subject is a
pronoun with nothing to refer to ("She moved to Pune": who?), when the words before the
verb are not a name ("Back in 2019 I", "Kiran has never"), or when the value cannot be
read cleanly ("Platform team within Engineering"). `extract_segments` says which and
why, and the pipeline records each such clause as UNPARSED or AMBIGUOUS.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime

from memorymesh.core.predicates import (
    PRODUCT_ALIASES, normalize_operator, product_key, slugify,
)
from memorymesh.core.timeutil import (
    DATE_EXPR_RE, MONTHS, RELATIVE_EXPR_RE, UNKNOWN_START, DateSpan, parse_date_expr,
    parse_relative_date, utcnow,
)
from memorymesh.extraction.base import (
    AMBIGUOUS, UNPARSED, DependencyCondition, ExtractedClaim, Segment,
)

BASE_CONFIDENCE = 0.95
GENERIC_CONFIDENCE = 0.8
HEDGE_FACTOR = 0.6 / 0.95  # a hedged clean match ends up at 0.6

# A product is any capitalised name directly before a version number ("MySQL 8.0",
# "Vue 3", "Node.js 20"), or a known spelling in any case ("py 3.12", "pg 15"). Not a
# fixed list of products (Decision 49).
_KNOWN_PRODUCTS = "|".join(re.escape(name) for name in sorted(
    set(PRODUCT_ALIASES) | set(PRODUCT_ALIASES.values()), key=len, reverse=True))
_NAMED_PRODUCT = r"(?-i:[A-Z][A-Za-z]*(?:[.-][A-Za-z]+)*)"
_PRODUCT_WORDS = rf"{_KNOWN_PRODUCTS}|{_NAMED_PRODUCT}"
_PRODUCT = rf"(?P<prod>{_PRODUCT_WORDS})"
# Capitalised words before a number that name a date, a place or a unit, not a product:
# "moved to March 2027", "is on Floor 3", "moved to Sector 62".
NOT_PRODUCTS = frozenset(MONTHS) | {
    "floor", "level", "sector", "block", "building", "tower", "wing", "phase", "room",
    "suite", "unit", "flat", "house", "plot", "rack", "row", "bay", "desk", "zone", "gate",
    "platform", "terminal", "station", "road", "street", "lane", "route", "line", "ward",
    "team", "group", "batch", "shift", "sprint", "week", "day", "year", "class", "grade",
    "stage", "step", "version", "page", "chapter",
    # Plan words (Decision 54): "Release 5", "Q3" and "H1" are stages, not products.
    "release", "milestone", "quarter", "q", "h", "fy",
}
_VER = r"v?(?P<ver>\d+(?:\.\d+)*)"

ENVIRONMENTS = {
    "staging": "staging", "stage": "staging", "production": "production",
    "prod": "production", "development": "development", "dev": "development",
    "test": "test", "qa": "qa",
}

# --- markers: hedges, negation, past ------------------------------------------------

HEDGE_RE = re.compile(
    r"^(?:i\s+heard(?:\s+that)?|apparently|supposedly|allegedly|maybe|perhaps|probably"
    r"|possibly|reportedly|presumably|rumou?r\s+has\s+it(?:\s+that)?"
    r"|someone\s+(?:said|mentioned)(?:\s+that)?|it\s+seems(?:\s+that)?"
    r"|(?:i'?m\s+)?not\s+sure,?\s+but|i\s+(?:think|guess|believe|suppose)(?:\s+that)?)"
    r"[,:]?\s+",
    re.I,
)
HEDGE_TRAILING_RE = re.compile(
    r",?\s+(?:i\s+(?:think|guess|believe|suppose)|maybe|probably|perhaps|apparently"
    r"|possibly)$", re.I)
HEDGE_INNER_RE = re.compile(
    r"\s+(?:probably|possibly|perhaps|apparently|maybe|supposedly|reportedly|allegedly)"
    r"(?=\s)", re.I)
# Lower case only: "May" is also a month.
MODAL_BE_RE = re.compile(r"\s+(?:might|may|could)\s+(?:still\s+)?be\s+")
MODAL_VERB_RE = re.compile(r"\s+(?:might|may|could)\s+(?P<verb>[a-z]+)\b")

NO_LONGER_RE = re.compile(r"\s+no\s+longer\s+", re.I)
ANYMORE_RE = re.compile(r",?\s+any\s?(?:more|longer)$", re.I)
NOT_BE_RE = re.compile(
    r"(?:\s+(?:(?:is|are|was|am)\s+not|isn['’]t|aren['’]t|wasn['’]t)|['’]m\s+not)\s+", re.I)
DO_NOT_RE = re.compile(
    r"\s+(?:does\s+not|do\s+not|did\s+not|doesn['’]t|don['’]t|didn['’]t)\s+(?P<verb>[a-z]+)\b",
    re.I)
# "has never lived in", "never worked at", "I've never used": the fact never held.
NEVER_RE = re.compile(
    r"(?:['’]ve|\s+(?:has|have|had))?\s+never\s+(?P<verb>[a-z]+)\b", re.I)
NEVER_VERBS = {"been": "is", "used": "uses", "run": "runs", "ran": "runs",
               "preferred": "prefers", "liked": "likes", "spoken": "speaks",
               "supported": "supports"}
STOPPED_RE = re.compile(r"\s+(?:has\s+)?(?:stopped|quit)\s+(?P<verb>[a-z]+ing)\b", re.I)

PAST_ADVERB_RE = re.compile(r"\s+(?:previously|formerly|earlier)(?=\s)", re.I)
USED_TO_RE = re.compile(r"\s+used\s+to\s+(?P<verb>[a-z]+)\b", re.I)
PAST_VERBS = {
    "lived": "lives", "resided": "resides", "stayed": "stays", "worked": "works",
    "was based": "is based", "was employed": "is employed", "was working": "is working",
    "was living": "is living", "was staying": "is staying",
}
PAST_VERB_RE = re.compile(
    r"\s+(?P<verb>" + "|".join(v.replace(" ", r"\s+") for v in PAST_VERBS) + r")(?=\s)"
    r"|\s+was\s+(?=an?\s)", re.I)
FILLER_RE = re.compile(r"\s+(?:recently|just|now|currently|already|still)(?=\s)", re.I)

ING_BASE = {
    "using": "use", "running": "run", "working": "work", "living": "live",
    "staying": "stay", "supporting": "support", "speaking": "speak",
    "preferring": "prefer", "residing": "reside", "hosting": "host",
}

# --- side information: dependencies, scopes, dates -----------------------------------

DEPENDENCY_RE = re.compile(
    r"\s*\(\s*requires\s+(?P<prod>[A-Za-z.]+)\s*(?P<op><=|>=|==|!=|=|<|>|≤|≥)\s*"
    r"(?P<ver>\d+(?:\.\d+)*)\s*\)",
    re.I,
)
ENV_RE = re.compile(
    r"\s+(?:in|on)\s+(?:the\s+)?(?P<env>staging|stage|production|prod|development|dev|test|qa)"
    r"(?:\s+environment)?\b",
    re.I,
)
REGION_RE = re.compile(r"\s+in\s+the\s+(?P<region>[A-Za-z-]+)\s+region\b", re.I)
NOW_RE = re.compile(r",?\s+(?:right\s+now|now|currently|today|at\s+the\s+moment)$", re.I)
_PREP = r"(?P<prep>in|since|from|during|as\s+of|on|starting|until)"
TRAILING_TIME_RE = re.compile(rf",?\s+{_PREP}\s+(?P<date>{DATE_EXPR_RE})$", re.I)
LEADING_TIME_RE = re.compile(rf"^{_PREP}\s+(?P<date>{DATE_EXPR_RE}),?\s+", re.I)
RELATIVE_TRAILING_RE = re.compile(rf",?\s+(?P<date>{RELATIVE_EXPR_RE})$", re.I)
RELATIVE_LEADING_RE = re.compile(rf"^(?P<date>{RELATIVE_EXPR_RE}),?\s+", re.I)

# --- names and subjects ----------------------------------------------------------------

# A place or organisation: capitalised words ("Tata Steel", "New York"), or one word.
# Case-sensitive even inside patterns compiled with re.I, so "office" is not a name.
_NAME = (r"(?-i:[A-Z0-9][\w&.'’-]*(?:\s+(?:(?:of|de|da|del|la|&)\s+)?[A-Z0-9][\w&.'’-]*)*"
         r"|[a-z][\w-]*)")
SYSTEM_WORDS = re.compile(
    r"\b(?:server|db|database|cluster|service|host|vm|instance|machine|api|app|application"
    r"|pipeline|box|container|worker|repo|repository|site|website|bot)s?\b", re.I)
ORG_WORDS = re.compile(
    r"\b(?:team|department|dept|org|organi[sz]ation|company|inc|ltd|llc|corp|corporation"
    r"|group|division|office|lab|labs|bank|university|college|school|startup|agency"
    r"|ministry|squad)\b", re.I)
SENTENCE_BREAK_RE = re.compile(r"(?<=[.!?])\s+(?=[A-Z\"'])")
CLAUSE_BREAK_RE = re.compile(r"\s*;\s*|,\s*but\s+|\s+but\s+|,?\s+and\s+(?:then\s+)?", re.I)
# Subjects that do not say who or what the sentence is about.
PRONOUN_RE = re.compile(
    r"(?:he|she|they|it|him|her|them|this|that|these|those|we|i|you|someone|somebody)", re.I)
LEADING_PRONOUN_RE = re.compile(r"^(?:he|she|they|it)\s+", re.I)

# First person at the start of a clause is about the speaker: one entity, "user".
USER = "user"
FIRST_PERSON_RE = re.compile(
    r"^(?:(?P<be>i['’]m|i\s+am)|(?P<has>i['’]ve|i\s+have)|(?P<would>i['’]d)|(?P<my>my)"
    r"|(?P<i>i|me))\s+(?P<rest>.+)$", re.I)
# Base-form verbs the patterns know, turned into third person after "I": "I live in".
FIRST_PERSON_VERBS = {"live", "reside", "stay", "work", "prefer", "like", "love", "enjoy",
                      "favour", "favor", "use", "run", "speak", "support", "host"}

# Words that never belong in a subject. When one is there, the pattern took in part of
# the sentence as the name: "I'm Ravi, I", "Kiran has never", "Got a call from Zoho and".
SUBJECT_NOISE_RE = re.compile(
    r",|\b(?:[Mm]e|[Mm]y|[Ww]e|[Uu]s|[Oo]ur|[Yy]ou|[Yy]our|[Hh]e|[Hh]is|[Ss]he|[Hh]er"
    r"|[Tt]hey|[Tt]hem|[Tt]heir|[Ii]ts?)\b"
    r"|\b(?i:and|or|but|so|because|then|also|really|never|not|got|get|gets|had|have|has"
    r"|was|were|am|is|are|been|did|does|do|will|would|can|could|should|might|must"
    r"|ago|yesterday|today|tomorrow)\b"
    r"|\b(?i:in|since|during|from|until|by)\s+(?:19|20)\d\d\b")
# A team or department value that still has a unit word inside it, or a "within"
# phrase, was not read cleanly: "Platform team within Engineering".
UNCLEAR_UNIT_RE = re.compile(
    r"\S\s+(?:department|dept|team|org|organisation|organization|division|group|squad)"
    r"\s+\S|\b(?:within|under|inside)\b", re.I)

# --- patterns, by kind of fact ---------------------------------------------------------

# Verbs that describe a bounded past episode ("briefly ran X in April").
_BOUNDED = r"briefly\s+ran|temporarily\s+ran|ran|was\s+running|was\s+on"
_STATE = (
    r"is\s+running|is\s+on|runs\s+on|now\s+uses|now\s+runs|uses|runs"
    r"|(?:was\s+|has\s+been\s+|has\s+)?"
    r"(?:migrated|upgraded|downgraded|switched|moved|updated|rolled\s+back)\s+to"
)
VERSION_RE = re.compile(
    rf"^(?P<subj>.+?)\s+(?:(?P<bounded>{_BOUNDED})|(?:{_STATE}))\s+{_PRODUCT}\s*{_VER}$", re.I)
VERSION_SWITCH_RE = re.compile(
    rf"^(?P<subj>.+?)\s+(?:has\s+|was\s+)?(?:switched|moved|migrated|upgraded|went|changed)"
    rf"\s+from\s+{_PRODUCT}\s*v?\d+(?:\.\d+)*\s+to\s+(?:(?P<prod2>{_PRODUCT_WORDS})\s*)?{_VER}$",
    re.I)
# "We upgraded Server N to Postgres 17": the thing upgraded is the subject.
VERSION_AGENT_RE = re.compile(
    rf"^(?:we|they|i|user|the\s+team|someone|ops|devops|admins?)\s+(?:have\s+|has\s+)?"
    rf"(?:upgraded|migrated|moved|switched|updated|downgraded|rolled\s+back)\s+(?P<subj>.+?)"
    rf"\s+to\s+{_PRODUCT}\s*{_VER}$", re.I)
# Only for negations: "doesn't use Postgres anymore" names no version.
VERSION_ANY_RE = re.compile(
    rf"^(?P<subj>.+?)\s+(?P<verb>uses|runs|runs\s+on|is\s+on|is\s+running)\s+{_PRODUCT}$", re.I)
SUPPORTS_RE = re.compile(
    r"^(?P<subj>.+?)\s+supports\s+(?:the\s+)?(?:library\s+)?(?P<lib>[\w.+-]+)(?:\s+library)?$",
    re.I,
)

_TO_PLACE = rf"(?:the\s+|our\s+|their\s+)?(?P<place>{_NAME})(?P<office>\s+office)?$"
OFFICE_OWN_RE = re.compile(
    r"^(?P<subj>.+?)(?:'s|’s)\s+office\s+is\s+(?:in|at)\s+(?:the\s+)?(?P<place>.+)$", re.I)
RESIDENCE_RE = re.compile(
    r"^(?P<subj>.+?)\s+(?:lives?\s+in|(?:is|are)\s+living\s+in|resides?\s+in"
    r"|(?:is|are)\s+residing\s+in|(?:is|are)\s+based\s+(?:in|at|out\s+of)"
    r"|(?:is|are)\s+staying\s+(?:in|at)|stays?\s+in"
    r"|(?:has\s+)?(?:moved|shifted|relocated)\s+(?:back\s+)?to"
    rf"|(?:has\s+)?(?:moved|shifted|relocated)\s+from\s+(?:the\s+)?{_NAME}\s+to)\s+{_TO_PLACE}",
    re.I)
WORKS_FROM_RE = re.compile(
    r"^(?P<subj>.+?)\s+works\s+(?:from|out\s+of)\s+(?:the\s+)?(?P<place>.+?)(?:\s+office)?$",
    re.I)
TRANSFER_RE = re.compile(
    r"^(?P<subj>.+?)\s+(?:was\s+|has\s+been\s+)?transferred\s+to\s+(?:the\s+|our\s+)?"
    r"(?P<place>.+?)(?:\s+office)?$", re.I)
# Values that are not places (Decision 54): a date, a quarter, a weekday or a bare number,
# and "<unit word> <number>" ("Sprint 14", "Floor 3"), with the unit words of NOT_PRODUCTS.
PLACE_PREDICATES = frozenset({"lives_in", "office_location"})
NOT_PLACE_RE = re.compile(
    rf"(?:{DATE_EXPR_RE}|{RELATIVE_EXPR_RE}|(?:Q[1-4]|H[12]|FY\s*\d{{2,4}})(?:\s+\d{{4}})?"
    r"|\d+|(?:mon|tues|wednes|thurs|fri|satur|sun)day)", re.I)
UNIT_NUMBER_RE = re.compile(r"(?P<word>[A-Za-z]+)\s*\d+[A-Za-z]?", re.I)
MOVED_OUT_RE = re.compile(
    rf"^(?P<subj>.+?)\s+(?:has\s+)?(?:moved|shifted)\s+out\s+of\s+(?:the\s+)?(?P<place>{_NAME})$",
    re.I)

TEAM_RE = re.compile(
    r"^(?P<subj>.+?)\s+(?:works|is)\s+(?:on|in)\s+the\s+(?P<team>.+?)\s+team"
    r"(?:\s+(?:in|within|of)\s+(?:the\s+)?(?P<dept>.+?)(?:\s+department)?)?$",
    re.I,
)
_UNIT = r"department|dept|team|org|organisation|organization|division|group|squad"
_DEPARTMENTS = (r"engineering|marketing|sales|finance|hr|human\s+resources|legal|product"
                r"|design|operations|support|research|platform|infrastructure|security|data"
                r"|accounts|administration")
JOINED_UNIT_RE = re.compile(
    rf"^(?P<subj>.+?)\s+(?:has\s+)?joined\s+(?:the\s+)?(?P<dept>(?:{_DEPARTMENTS})|.+?\s+(?:{_UNIT}))$",
    re.I)
DEPARTMENT_RE = re.compile(
    r"^(?P<subj>.+?)\s+(?:works\s+in|is\s+part\s+of)\s+(?:the\s+)?(?P<dept>.+?)"
    rf"(?:\s+(?:{_UNIT}))?$",
    re.I,
)
EMPLOY_RE = re.compile(
    r"^(?P<subj>.+?)\s+(?:works?\s+(?:at|for)|(?:is|are)\s+working\s+(?:at|for)"
    r"|is\s+employed\s+(?:by|at|with)|(?:has\s+)?joined|started\s+(?:working\s+)?(?:at|for|with)"
    r"|is\s+(?:a|an)\s+[\w\s-]{1,40}?\s+(?:at|with|for))"
    rf"\s+(?:the\s+)?(?P<org>{_NAME})$", re.I)
LEAVE_RE = re.compile(
    rf"^(?P<subj>.+?)\s+(?:has\s+)?(?:left|quit|resigned\s+from)\s+(?:the\s+)?(?P<org>{_NAME})$",
    re.I)

PREFER_RE = re.compile(
    r"^(?P<subj>.+?)\s+(?:prefers?|likes?|loves?|enjoys?|favou?rs?|mostly\s+uses?"
    r"|would\s+rather\s+(?:use|have|drink|eat|read|watch|play))\s+(?P<val>.+?)"
    r"(?:\s+for\s+(?P<use>.+?))?(?:\s+(?:over|to|instead\s+of|rather\s+than)\s+.+)?$",
    re.I)
USE_FILLER_RE = re.compile(
    r"\s+(?:development|dev|work|projects?|tasks?|services?|code|coding|stuff|things)$", re.I)

SPEAKS_RE = re.compile(r"^(?P<subj>.+?)\s+speaks\s+(?P<langs>.+)$", re.I)
BORN_RE = re.compile(r"^(?P<subj>.+?)\s+was\s+born\s+in\s+(?P<place>.+)$", re.I)
# "Rita's favourite editor is Neovim": a preference for one use, not a new attribute
# (Decision 50). "backend language" is for backend, as in "prefers Go for backend".
FAVOURITE_RE = re.compile(
    r"^(?P<subj>.+?)(?:'s|’s)\s+favou?rite\s+(?P<thing>[A-Za-z][A-Za-z ]{0,40}?)\s+is\s+"
    r"(?P<val>.+)$", re.I)
KIND_WORDS_RE = re.compile(r"(?<=\S)\s+(?:language|framework|tool|library|stack)s?$", re.I)
GENERIC_RE = re.compile(
    r"^(?P<subj>.+?)(?:'s|’s)\s+(?P<attr>[A-Za-z][A-Za-z ]{1,40}?)\s+is\s+(?P<val>.+)$", re.I
)

# How a clause with no subject or verb of its own continues the clause before it:
# "lives in Delhi and [lives in] Mumbai", "runs Python 3.11 and [uses] Postgres 14".
CONTINUATION_VERBS = {
    "lives_in": "lives in", "works_at": "works at", "prefers": "prefers",
    "speaks_language": "speaks", "supports_library": "supports",
}


def _clean_subject(subject: str) -> str:
    subject = re.sub(r"\s+", " ", subject).strip(" ,")
    return re.sub(r"^the\s+", "", subject, flags=re.I)


def _product(name: str) -> str | None:
    """The product in a version predicate ("MySQL" -> "mysql"), or None for a word that
    names a date, a place or a unit."""
    return None if name.lower() in NOT_PRODUCTS else product_key(name)


def _subject_kind(subject: str) -> str:
    """"system", "org" or "person", from the words in the name."""
    if SYSTEM_WORDS.search(subject):
        return "system"
    if ORG_WORDS.search(subject):
        return "org"
    return "person"


def _present(verb: str) -> str:
    """Third person present: live -> lives, use -> uses, go -> goes, be -> is."""
    verb = verb.lower()
    irregular = {"be": "is", "have": "has", "do": "does", "go": "goes"}
    if verb in irregular:
        return irregular[verb]
    if re.search(r"(?:s|sh|ch|x|z|o)$", verb):
        return verb + "es"
    if re.search(r"[^aeiou]y$", verb):
        return verb[:-1] + "ies"
    return verb + "s"


def use_context(use: str | None) -> dict[str, str]:
    """'for frontend development' -> {'use': 'frontend'}."""
    if not use:
        return {}
    use = USE_FILLER_RE.sub("", use.strip()).strip().lower()
    use = re.sub(r"^(?:the|my|our|his|her|their)\s+", "", use)
    return {"use": use} if use else {}


def favourite_use(thing: str) -> dict[str, str]:
    """'editor' -> {'use': 'editor'}; 'backend language' -> {'use': 'backend'}."""
    return use_context(KIND_WORDS_RE.sub("", thing.strip()))


def _first_person(core: str) -> tuple[str, bool]:
    """'I live in Pune' -> 'user lives in Pune'; "I'm based in" -> 'user is based in'.

    Also returns whether the clause was in the first person.
    """
    m = FIRST_PERSON_RE.match(core)
    if not m:
        return core, False
    rest = m["rest"]
    if m["be"]:
        return f"{USER} is {rest}", True
    if m["has"]:
        return f"{USER} has {rest}", True
    if m["would"]:
        return f"{USER} would {rest}", True
    if m["my"]:
        return f"{USER}'s {rest}", True
    verb, _, tail = rest.partition(" ")
    if verb.lower() in FIRST_PERSON_VERBS:
        verb = _present(verb)
    return f"{USER} {verb} {tail}".strip(), True


def _subject_problem(subject: str, first_person: bool = False) -> str | None:
    """Why `subject` is not a name, or None. A bare pronoun is handled elsewhere.

    In a first-person clause the subject is exactly "user": "user honestly" means a
    word came between "I" and the verb that no pattern knows.
    """
    words = subject.split()
    # "I" is a pronoun, except as a letter name after a system or org word ("Server I").
    stray_i = any(w == "I" and not (i and (SYSTEM_WORDS.fullmatch(words[i - 1])
                                           or ORG_WORDS.fullmatch(words[i - 1])))
                  for i, w in enumerate(words))
    extra = first_person and len(words) > 1 and words[0].lower() == USER
    if stray_i or extra or SUBJECT_NOISE_RE.search(subject):
        return (f"could not tell who or what this is about: '{subject}' is not a name "
                "(the words before the verb include more than the subject)")
    return None


def _looks_like_person(subject: str) -> bool:
    """A person is the speaker or a capitalised name without a system or org word.
    "the launch" or "the meeting" is not: `_clean_subject` leaves "launch" and "meeting"."""
    return subject == USER or (subject[:1].isupper() and _subject_kind(subject) == "person")


def _place_problem(predicate: str, subject: str, value: str) -> str | None:
    """Why a home or office cannot be stored as it was read, or None (Decision 54).

    D5: a home belongs to a person; an office to a person, a team, an org or a system.
    The value must name a place, not a date ("March 2027") or a unit ("Sprint 14").
    """
    if predicate not in PLACE_PREDICATES:
        return None
    if not PRONOUN_RE.fullmatch(subject) and not _looks_like_person(subject):
        if predicate == "lives_in":
            return (f"'{subject}' does not look like a person, so '{value}' cannot be read "
                    "as where they live")
        if _subject_kind(subject) == "person":
            return (f"'{subject}' is not a person, team, organisation or system, so "
                    f"'{value}' cannot be read as its office")
    if NOT_PLACE_RE.fullmatch(value):
        return f"'{value}' is a date or a number, not a place"
    unit = UNIT_NUMBER_RE.fullmatch(value)
    if unit and unit["word"].lower() in NOT_PRODUCTS:
        return f"'{value}' names a unit or a stage ('{unit['word']}'), not a place"
    return None


def _value_problem(predicate: str, value: str) -> str | None:
    """Why `value` cannot be stored as it was read, or None."""
    if PRONOUN_RE.fullmatch(value):
        return f"the value '{value}' does not say what it refers to"
    if predicate == "works_in" and UNCLEAR_UNIT_RE.search(value):
        return f"the team or department '{value}' could not be read cleanly"
    return None


@dataclass
class Match:
    subject: str
    subject_type: str
    predicate: str
    value: str
    confidence: float = BASE_CONFIDENCE
    bounded: bool = False          # a past episode verb: "in April" means all of April
    negated: bool = False          # the verb itself negates: "left", "moved out of"
    context: dict | None = None


@dataclass
class Clause:
    claims: list[ExtractedClaim]
    problem: str | None = None
    detail: str = ""


class RuleBasedExtractor:
    name = "rule_based"

    def extract(self, text: str, reference_time: datetime | None = None) -> list[ExtractedClaim]:
        return [claim for segment in self.extract_segments(text, reference_time)
                for claim in segment.claims]

    def extract_segments(self, text: str,
                         reference_time: datetime | None = None) -> list[Segment]:
        """One segment per clause, with its character offsets in `text`."""
        segments = []
        for start, end in self._sentence_spans(text):
            segments.extend(self._sentence_segments(text, start, end, reference_time))
        return segments

    @staticmethod
    def _sentence_spans(text: str) -> list[tuple[int, int]]:
        """(start, end) of each non-empty sentence, without surrounding whitespace."""
        bounds, start = [], 0
        for match in SENTENCE_BREAK_RE.finditer(text):
            bounds.append((start, match.start()))
            start = match.end()
        bounds.append((start, len(text)))
        spans = []
        for begin, finish in bounds:
            chunk = text[begin:finish]
            if chunk.strip():
                spans.append((begin + len(chunk) - len(chunk.lstrip()),
                              begin + len(chunk.rstrip())))
        return spans

    # -- clauses ---------------------------------------------------------------------

    def _sentence_segments(self, text: str, start: int, end: int,
                           reference_time: datetime | None) -> list[Segment]:
        sentence = text[start:end]
        if sentence.rstrip().endswith("?"):
            return [Segment(sentence, start, end, [], UNPARSED,
                            "this is a question, not a statement")]
        # A hedge at the start of the sentence covers all of its clauses.
        hedge = HEDGE_RE.match(sentence)
        offset = hedge.end() if hedge else 0
        pieces = self._split(sentence, offset)
        hedged = bool(hedge)

        segments: list[Segment] = []
        previous: list[ExtractedClaim] = []
        for index, (begin, finish, is_and) in enumerate(pieces):
            piece = sentence[begin:finish]
            clause = self._read_clause(piece, reference_time, sentence, hedged)
            if index > 0:
                clause = self._continue(piece, clause, previous, reference_time, sentence,
                                        hedged)
                if not clause.claims and is_and and segments:
                    # Maybe not a clause of its own: the "and" was part of the previous
                    # one. Never give up a clause that was understood for one that is not.
                    merged_start = segments[-1].start - start
                    merged = self._read_clause(sentence[merged_start:finish], reference_time,
                                               sentence, hedged)
                    if merged.claims or not segments[-1].claims:
                        segments.pop()
                        clause, begin = merged, merged_start
            # The first segment keeps a leading hedge ("Maybe ...") in its text and span,
            # so the evidence shows why the claim is uncertain.
            seg_start, seg_end = start + (0 if index == 0 else begin), start + finish
            seg_text = text[seg_start:seg_end]
            if clause.claims:
                vague = sorted({c.subject for c in clause.claims
                                if PRONOUN_RE.fullmatch(c.subject)})
                if vague:
                    segments.append(Segment(
                        seg_text, seg_start, seg_end, [], AMBIGUOUS,
                        f"the subject '{vague[0]}' does not say who or what this is about"))
                    continue
                for claim in clause.claims:
                    claim.span_start, claim.span_end = seg_start, seg_end
                segments.append(Segment(seg_text, seg_start, seg_end, clause.claims))
                previous = clause.claims
            else:
                segments.append(Segment(seg_text, seg_start, seg_end, [],
                                        clause.problem or UNPARSED,
                                        clause.detail or "no known sentence pattern matched"))
        return segments

    @staticmethod
    def _split(sentence: str, offset: int) -> list[tuple[int, int, bool]]:
        """(start, end, follows_and) of each candidate clause, offsets in `sentence`."""
        pieces, begin, follows_and = [], offset, False
        for match in CLAUSE_BREAK_RE.finditer(sentence, offset):
            if match.start() > begin:
                pieces.append((begin, match.start(), follows_and))
            begin = match.end()
            follows_and = "and" in match.group(0).lower()
        pieces.append((begin, len(sentence), follows_and))
        return [p for p in pieces if sentence[p[0]:p[1]].strip(" .!?,")]

    def _continue(self, piece: str, clause: Clause, previous: list[ExtractedClaim],
                  reference_time: datetime | None, sentence: str, hedged: bool) -> Clause:
        """Read a later clause that may lean on the one before it for its subject or verb."""
        named = [c for c in clause.claims if not PRONOUN_RE.fullmatch(c.subject)]
        if named or not previous:
            return clause
        subject, predicate = previous[0].subject, previous[0].predicate
        rest = LEADING_PRONOUN_RE.sub("", piece.strip())
        attempts = [f"{subject} {rest}"]
        verb = CONTINUATION_VERBS.get(predicate)
        if verb:
            attempts.append(f"{subject} {verb} {rest}")
        if predicate.startswith("uses_") and predicate.endswith("_version"):
            product = predicate[len("uses_"):-len("_version")]
            name = "-".join(part.capitalize() for part in product.split("_"))
            with_product = re.sub(r"\b(v?\d+(?:\.\d+)+|\d+)\s*([.!?]?)$", rf"{name} \1\2", rest)
            # "... and Server N runs 5.7" has its own subject: only the product is missing
            attempts.insert(0, with_product)
            attempts.append(f"{subject} {with_product}")
            attempts.append(f"{subject} uses {rest}")
        for attempt in attempts:
            found = self._read_clause(attempt, reference_time, sentence, hedged)
            if found.claims:
                return found
        return clause

    # -- one clause --------------------------------------------------------------------

    def _read_clause(self, clause: str, reference_time: datetime | None, raw_text: str,
                     hedged: bool = False) -> Clause:
        core = " " + clause.strip().rstrip(".!?").strip()
        core, found_hedge = self._strip_hedges(core)
        hedged = hedged or found_hedge
        core, negated, never = self._strip_negation(core)
        core, past = self._strip_past(core)

        dependencies: list[DependencyCondition] = []
        for match in DEPENDENCY_RE.finditer(core):
            product = _product(match["prod"])
            if product:
                dependencies.append(DependencyCondition(
                    predicate=f"uses_{product}_version",
                    operator=normalize_operator(match["op"]),
                    value=match["ver"],
                ))
        core = DEPENDENCY_RE.sub("", core).strip()

        context: dict[str, str] = {}
        span: DateSpan | None = None
        prep = None
        leading = LEADING_TIME_RE.match(core)
        relative = RELATIVE_LEADING_RE.match(core)
        if leading:
            span, prep = parse_date_expr(leading["date"], reference_time), leading["prep"]
            core = core[leading.end():]
        elif relative and reference_time is not None:
            span, prep = parse_relative_date(relative["date"], reference_time), "in"
            core = core[relative.end():]
        # Peel trailing modifiers in any order: "... in staging in April 2025 now".
        changed = True
        while changed:
            changed = False
            if NOW_RE.search(core):
                core, changed = NOW_RE.sub("", core), True
            trailing = TRAILING_TIME_RE.search(core)
            if trailing and span is None:
                span, prep = parse_date_expr(trailing["date"], reference_time), trailing["prep"]
                core, changed = core[: trailing.start()], True
            relative = RELATIVE_TRAILING_RE.search(core)
            if relative and span is None and reference_time is not None:
                span, prep = parse_relative_date(relative["date"], reference_time), "in"
                core, changed = core[: relative.start()], True
            env = ENV_RE.search(core)
            if env:
                context["environment"] = ENVIRONMENTS[env["env"].lower()]
                core, changed = core[: env.start()] + core[env.end():], True
            region = REGION_RE.search(core)
            if region:
                context["region"] = region["region"].lower()
                core, changed = core[: region.start()] + core[region.end():], True
        core, first_person = _first_person(FILLER_RE.sub("", " " + core).strip(" ,"))

        matches = self._match(core, negated)
        if not matches:
            return Clause([])
        for m in matches:
            problem = (None if PRONOUN_RE.fullmatch(m.subject)
                       else _subject_problem(m.subject, first_person))
            problem = (problem or _value_problem(m.predicate, m.value)
                       or _place_problem(m.predicate, m.subject, m.value))
            if problem:
                return Clause([], UNPARSED, problem)
        factor = HEDGE_FACTOR if hedged else 1.0
        claims = []
        for m in matches:
            valid_from, valid_to = self._window(span, prep, m.bounded, past,
                                                negated or m.negated, reference_time)
            claims.append(ExtractedClaim(
                subject=m.subject, subject_type=m.subject_type, predicate=m.predicate,
                object_value=m.value, context={**context, **(m.context or {})},
                valid_from=valid_from, valid_to=valid_to,
                extraction_confidence=round(m.confidence * factor, 4),
                dependencies=list(dependencies), raw_text=raw_text, hedged=hedged,
                negated=negated or m.negated, never=never, method="rule",
            ))
        return Clause(claims)

    @staticmethod
    def _strip_hedges(core: str) -> tuple[str, bool]:
        stripped = HEDGE_RE.sub("", core.strip(), count=1)
        hedged = stripped != core.strip()
        core = " " + stripped
        for pattern, replacement in ((HEDGE_TRAILING_RE, ""), (HEDGE_INNER_RE, ""),
                                     (MODAL_BE_RE, " is ")):
            core, count = pattern.subn(replacement, core)
            hedged = hedged or count > 0
        core, count = MODAL_VERB_RE.subn(lambda m: " " + _present(m["verb"]), core)
        return core, hedged or count > 0

    @staticmethod
    def _strip_negation(core: str) -> tuple[str, bool, bool]:
        """The core without negation words; negated; and whether it was "never"."""
        core, never = NEVER_RE.subn(
            lambda m: " " + NEVER_VERBS.get(m["verb"].lower(), m["verb"]), core)
        negated = never > 0
        for pattern, replacement in (
            (NO_LONGER_RE, " "), (ANYMORE_RE, ""), (NOT_BE_RE, " is "),
            (DO_NOT_RE, lambda m: " " + _present(m["verb"])),
            (STOPPED_RE, lambda m: " " + _present(ING_BASE.get(m["verb"].lower(),
                                                                m["verb"][:-3]))),
        ):
            core, count = pattern.subn(replacement, core)
            negated = negated or count > 0
        return core, negated, never > 0

    @staticmethod
    def _strip_past(core: str) -> tuple[str, bool]:
        core, adverbs = PAST_ADVERB_RE.subn("", core)
        core, used_to = USED_TO_RE.subn(lambda m: " " + _present(m["verb"]), core)

        def present(match: re.Match) -> str:
            if not match["verb"]:
                return " is "
            return " " + PAST_VERBS[re.sub(r"\s+", " ", match["verb"].lower())]

        core, verbs = PAST_VERB_RE.subn(present, core)
        return core, bool(used_to or verbs)

    @staticmethod
    def _window(span: DateSpan | None, prep: str | None, bounded: bool, past: bool,
                negated: bool, reference_time: datetime | None):
        """valid_from and valid_to of a claim from its date phrase and tense."""
        prep_key = re.sub(r"\s+", " ", prep.lower()) if prep else None
        if past and not negated:
            end = reference_time or utcnow()
            if span is None:
                return UNKNOWN_START, end
            if prep_key in ("in", "during", "on"):
                return span.start, span.end
            if prep_key == "until":
                return UNKNOWN_START, span.start
            return span.start, end
        if span is None:
            return None, None
        if prep_key == "until":
            return (None, None) if negated else (None, span.start)
        valid_to = span.end if bounded and prep_key in ("in", "during", "on") else None
        return span.start, None if negated else valid_to

    # -- patterns ----------------------------------------------------------------------

    @staticmethod
    def _match(core: str, negated: bool = False) -> list[Match]:
        """The facts stated by a plain present-tense clause, tried in order."""
        for pattern in (VERSION_RE, VERSION_SWITCH_RE, VERSION_AGENT_RE):
            m = pattern.match(core)
            product = _product(m["prod"]) if m else None
            if product and m.groupdict().get("prod2") and _product(m["prod2"]) != product:
                product = None  # "from MySQL 5.7 to Postgres 16": not a new MySQL version
            if product:
                bounded = bool(m.groupdict().get("bounded"))
                return [Match(_clean_subject(m["subj"]), "system", f"uses_{product}_version",
                              m["ver"], bounded=bounded)]
        m = VERSION_ANY_RE.match(core) if negated else None
        product = _product(m["prod"]) if m else None
        if product and re.sub(r"\s+", " ", m["verb"].lower()) == "is on" \
                and not re.fullmatch(_KNOWN_PRODUCTS, m["prod"], re.I):
            product = None  # "is no longer on Payments": a team or a place, not a product
        if product:
            return [Match(_clean_subject(m["subj"]), "system", f"uses_{product}_version", "")]

        m = SUPPORTS_RE.match(core)
        if m:
            return [Match(_clean_subject(m["subj"]), "system", "supports_library", m["lib"])]

        m = OFFICE_OWN_RE.match(core)
        if m:
            return [Match(_clean_subject(m["subj"]), "person", "office_location",
                          m["place"].strip())]
        m = RESIDENCE_RE.match(core)
        if m:
            subject = _clean_subject(m["subj"])
            kind = _subject_kind(subject)
            predicate = ("lives_in" if kind == "person" and not m["office"]
                         else "office_location")
            return [Match(subject, kind, predicate, m["place"].strip())]
        m = MOVED_OUT_RE.match(core)
        if m:
            return [Match(_clean_subject(m["subj"]), "person", "lives_in", m["place"].strip(),
                          negated=True)]
        for pattern in (WORKS_FROM_RE, TRANSFER_RE):
            m = pattern.match(core)
            if m:
                return [Match(_clean_subject(m["subj"]), "person", "office_location",
                              m["place"].strip())]

        m = TEAM_RE.match(core)
        if m:
            team, dept = m["team"].strip(), m["dept"]
            value = f"{dept.strip()}/{team}" if dept else team
            return [Match(_clean_subject(m["subj"]), "person", "works_in", value)]
        m = JOINED_UNIT_RE.match(core) or DEPARTMENT_RE.match(core)
        if m:
            dept = re.sub(rf"\s+(?:{_UNIT})$", "", m["dept"].strip(), flags=re.I)
            return [Match(_clean_subject(m["subj"]), "person", "works_in", dept)]
        m = EMPLOY_RE.match(core)
        if m:
            return [Match(_clean_subject(m["subj"]), "person", "works_at", m["org"].strip())]
        m = LEAVE_RE.match(core)
        if m:
            return [Match(_clean_subject(m["subj"]), "person", "works_at", m["org"].strip(),
                          negated=True)]

        m = PREFER_RE.match(core)
        if m:
            value = re.sub(r"^(?:a|an|the)\s+", "", m["val"].strip(), flags=re.I)
            if value and len(value.split()) <= 6:
                return [Match(_clean_subject(m["subj"]), "person", "prefers", value,
                              context=use_context(m["use"]))]

        m = SPEAKS_RE.match(core)
        if m:
            languages = [p.strip() for p in re.split(r",|\band\b|&", m["langs"]) if p.strip()]
            return [Match(_clean_subject(m["subj"]), "person", "speaks_language", language)
                    for language in languages]

        m = BORN_RE.match(core)
        if m:
            return [Match(_clean_subject(m["subj"]), "person", "born_in", m["place"].strip())]

        m = FAVOURITE_RE.match(core)
        if m:
            value = re.sub(r"^(?:a|an|the)\s+", "", m["val"].strip(), flags=re.I)
            if value and len(value.split()) <= 6:
                return [Match(_clean_subject(m["subj"]), "person", "prefers", value,
                              context=favourite_use(m["thing"]))]

        m = GENERIC_RE.match(core)
        if m:
            return [Match(_clean_subject(m["subj"]), "thing", slugify(m["attr"]),
                          m["val"].strip(), confidence=GENERIC_CONFIDENCE)]
        return []
