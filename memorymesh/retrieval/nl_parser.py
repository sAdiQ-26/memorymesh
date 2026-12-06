"""Rule-based parser: a natural-language question -> a structured query.

It recognises:
- the subject, by matching known entity names and aliases in the question
- the predicate, by registry keywords (longest keyword wins)
- a context scope ("in staging")
- one date, as valid time ("as of March 2025") or, with a belief verb, as
  record time ("what did the system believe on May 1")
- history questions ("history", "timeline", "over time")

It does not understand arbitrary language. Anything it cannot place is left
as None and the caller falls back to a wider lookup.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from memorymesh.core.predicates import REGISTRY, PredicateRegistry
from memorymesh.core.timeutil import DATE_EXPR_RE, parse_date_expr
from memorymesh.extraction.rule_based import ENVIRONMENTS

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


@dataclass
class ParsedQuery:
    question: str
    subject: str | None = None
    predicate: str | None = None
    context: dict[str, str] = field(default_factory=dict)
    as_of_valid_time: datetime | None = None
    as_of_record_time: datetime | None = None
    mode: str = "current"  # current | history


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


def find_predicate(question: str, registry: PredicateRegistry = REGISTRY) -> str | None:
    haystack = _words(question)
    best: tuple[int, str] | None = None
    for spec in registry.specs():
        for keyword in spec.keywords:
            needle = _words(keyword)
            if needle in haystack and (best is None or len(needle) > best[0]):
                best = (len(needle), spec.name)
    return best[1] if best else None


def parse_question(
    question: str,
    entity_names: dict[str, list[str]],
    reference: datetime,
    registry: PredicateRegistry = REGISTRY,
) -> ParsedQuery:
    """`entity_names` maps canonical name -> aliases. `reference` supplies missing years."""
    parsed = ParsedQuery(question=question)
    parsed.subject = find_subject(question, entity_names)
    parsed.predicate = find_predicate(question, registry)

    env = ENV_RE.search(question)
    if env:
        parsed.context["environment"] = ENVIRONMENTS[env["env"].lower()]
    region = REGION_RE.search(question)
    if region:
        parsed.context["region"] = region["region"].lower()

    date = DATE_RE.search(question)
    if date:
        span = parse_date_expr(date["date"], reference)
        if span is not None:
            if BELIEF_RE.search(question):
                # "believed on May 1" includes everything learned during that day.
                parsed.as_of_record_time = span.end - timedelta(seconds=1)
            else:
                parsed.as_of_valid_time = span.start

    if HISTORY_RE.search(question):
        parsed.mode = "history"
    return parsed
