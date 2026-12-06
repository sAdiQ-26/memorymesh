"""Deterministic, pattern-based extractor. Needs no API key.

Pipeline for each sentence:
1. Strip hedges ("I heard ..."), which lower extraction confidence.
2. Pull out side information: dependency conditions ("(requires Python <= 3.11)"),
   time phrases ("in April 2025"), and context scopes ("in staging").
3. Match the remaining core sentence against an ordered list of patterns.

It only understands the sentence shapes listed in PATTERNS. A sentence that
matches none of them, or whose subject is a pronoun ("She moved to Pune": who?),
yields no claims; `extract_segments` says which and why, and the pipeline records
each such sentence as UNPARSED.
"""

from __future__ import annotations

import re
from datetime import datetime

from memorymesh.core.predicates import normalize_operator, slugify
from memorymesh.core.timeutil import DATE_EXPR_RE, parse_date_expr
from memorymesh.extraction.base import (
    AMBIGUOUS, UNPARSED, DependencyCondition, ExtractedClaim, Segment,
)

BASE_CONFIDENCE = 0.95
GENERIC_CONFIDENCE = 0.8
HEDGE_FACTOR = 0.6 / 0.95  # a hedged clean match ends up at 0.6

PRODUCTS = {
    "python": "python", "py": "python",
    "postgres": "postgres", "postgresql": "postgres", "pg": "postgres",
    "node": "node", "nodejs": "node", "node.js": "node",
}
_PRODUCT = r"(?P<prod>python|py|postgresql|postgres|pg|node\.js|nodejs|node)"

ENVIRONMENTS = {
    "staging": "staging", "stage": "staging", "production": "production",
    "prod": "production", "development": "development", "dev": "development",
    "test": "test", "qa": "qa",
}

HEDGE_RE = re.compile(
    r"^(?:i\s+heard(?:\s+that)?|apparently|supposedly|allegedly|maybe"
    r"|rumou?r\s+has\s+it(?:\s+that)?|someone\s+(?:said|mentioned)(?:\s+that)?"
    r"|i\s+think(?:\s+that)?)[,:]?\s+",
    re.I,
)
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

# Verbs that describe a bounded past episode ("briefly ran X in April").
_BOUNDED = r"briefly\s+ran|temporarily\s+ran|ran|was\s+running|was\s+on"
_STATE = (
    r"is\s+running|is\s+on|runs\s+on|now\s+uses|now\s+runs|uses|runs"
    r"|(?:was\s+|has\s+been\s+|has\s+)?"
    r"(?:migrated|upgraded|downgraded|switched|moved|updated|rolled\s+back)\s+to"
)
VERSION_RE = re.compile(
    rf"^(?P<subj>.+?)\s+(?:(?P<bounded>{_BOUNDED})|(?:{_STATE}))\s+{_PRODUCT}\s*"
    r"v?(?P<ver>\d+(?:\.\d+)*)$",
    re.I,
)
SUPPORTS_RE = re.compile(
    r"^(?P<subj>.+?)\s+supports\s+(?:the\s+)?(?:library\s+)?(?P<lib>[\w.+-]+)(?:\s+library)?$",
    re.I,
)
OFFICE_RES = [re.compile(p, re.I) for p in (
    r"^(?P<subj>.+?)(?:'s|’s)\s+office\s+is\s+(?:in|at)\s+(?P<place>.+)$",
    r"^(?P<subj>.+?)\s+is\s+based\s+(?:in|at|out\s+of)\s+(?:the\s+)?(?P<place>.+?)(?:\s+office)?$",
    r"^(?P<subj>.+?)\s+works\s+(?:from|out\s+of)\s+(?:the\s+)?(?P<place>.+?)(?:\s+office)?$",
    r"^(?P<subj>.+?)\s+(?:moved|relocated|transferred)\s+to\s+(?:the\s+)?(?P<place>.+?)"
    r"(?:\s+office)?$",
)]
TEAM_RE = re.compile(
    r"^(?P<subj>.+?)\s+(?:works|is)\s+(?:on|in)\s+the\s+(?P<team>.+?)\s+team"
    r"(?:\s+(?:in|within|of)\s+(?:the\s+)?(?P<dept>.+?)(?:\s+department)?)?$",
    re.I,
)
DEPARTMENT_RE = re.compile(
    r"^(?P<subj>.+?)\s+(?:works\s+in|is\s+part\s+of|joined)\s+(?:the\s+)?(?P<dept>.+?)"
    r"(?:\s+(?:department|org|organisation|organization))?$",
    re.I,
)
SPEAKS_RE = re.compile(r"^(?P<subj>.+?)\s+speaks\s+(?P<langs>.+)$", re.I)
BORN_RE = re.compile(r"^(?P<subj>.+?)\s+was\s+born\s+in\s+(?P<place>.+)$", re.I)
GENERIC_RE = re.compile(
    r"^(?P<subj>.+?)(?:'s|’s)\s+(?P<attr>[A-Za-z][A-Za-z ]{1,40}?)\s+is\s+(?P<val>.+)$", re.I
)


SENTENCE_BREAK_RE = re.compile(r"(?<=[.!?])\s+(?=[A-Z\"'])")
# Subjects that do not say who or what the sentence is about.
PRONOUN_RE = re.compile(
    r"(?:he|she|they|it|him|her|them|this|that|these|those|we|i|you|someone|somebody)", re.I)


def _clean_subject(subject: str) -> str:
    subject = re.sub(r"\s+", " ", subject).strip(" ,")
    return re.sub(r"^the\s+", "", subject, flags=re.I)


class RuleBasedExtractor:
    name = "rule_based"

    def extract(self, text: str, reference_time: datetime | None = None) -> list[ExtractedClaim]:
        return [claim for segment in self.extract_segments(text, reference_time)
                for claim in segment.claims]

    def extract_segments(self, text: str,
                         reference_time: datetime | None = None) -> list[Segment]:
        """One segment per sentence, with its character offsets in `text`."""
        segments = []
        for start, end in self._sentence_spans(text):
            sentence = text[start:end]
            claims = self._extract_sentence(sentence, reference_time)
            vague = sorted({c.subject for c in claims if PRONOUN_RE.fullmatch(c.subject)})
            if vague:
                segments.append(Segment(
                    sentence, start, end, [], AMBIGUOUS,
                    f"the subject '{vague[0]}' does not say who or what this is about"))
            elif claims:
                segments.append(Segment(sentence, start, end, claims))
            else:
                segments.append(Segment(sentence, start, end, [], UNPARSED,
                                        "no known sentence pattern matched"))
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

    def _extract_sentence(self, sentence: str, reference_time: datetime | None):
        core = sentence.strip().rstrip(".!?").strip()
        confidence_factor = 1.0

        hedge = HEDGE_RE.match(core)
        if hedge:
            core = core[hedge.end():]
            confidence_factor = HEDGE_FACTOR

        dependencies: list[DependencyCondition] = []
        for match in DEPENDENCY_RE.finditer(core):
            product = PRODUCTS.get(match["prod"].lower())
            if product:
                dependencies.append(DependencyCondition(
                    predicate=f"uses_{product}_version",
                    operator=normalize_operator(match["op"]),
                    value=match["ver"],
                ))
        core = DEPENDENCY_RE.sub("", core).strip()

        context: dict[str, str] = {}
        span = prep = None
        leading = LEADING_TIME_RE.match(core)
        if leading:
            span, prep = parse_date_expr(leading["date"], reference_time), leading["prep"]
            core = core[leading.end():]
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
            env = ENV_RE.search(core)
            if env:
                context["environment"] = ENVIRONMENTS[env["env"].lower()]
                core, changed = core[: env.start()] + core[env.end():], True
            region = REGION_RE.search(core)
            if region:
                context["region"] = region["region"].lower()
                core, changed = core[: region.start()] + core[region.end():], True
        core = core.strip(" ,")

        matched = self._match(core)
        if not matched:
            return []

        results = []
        for subject, subject_type, predicate, value, confidence, bounded in matched:
            valid_from = valid_to = None
            if span is not None:
                prep_key = re.sub(r"\s+", " ", prep.lower())
                if prep_key == "until":
                    valid_to = span.start
                else:
                    valid_from = span.start
                    if bounded and prep_key in ("in", "during", "on"):
                        valid_to = span.end
            results.append(ExtractedClaim(
                subject=subject, subject_type=subject_type, predicate=predicate,
                object_value=value, context=dict(context), valid_from=valid_from,
                valid_to=valid_to, extraction_confidence=round(confidence * confidence_factor, 4),
                dependencies=list(dependencies), raw_text=sentence,
            ))
        return results

    @staticmethod
    def _match(core: str) -> list[tuple[str, str, str, str, float, bool]]:
        """Return (subject, subject_type, predicate, value, confidence, bounded) tuples."""
        m = VERSION_RE.match(core)
        if m:
            product = PRODUCTS[m["prod"].lower()]
            return [(_clean_subject(m["subj"]), "system", f"uses_{product}_version",
                     m["ver"], BASE_CONFIDENCE, bool(m["bounded"]))]

        m = SUPPORTS_RE.match(core)
        if m:
            return [(_clean_subject(m["subj"]), "system", "supports_library",
                     m["lib"], BASE_CONFIDENCE, False)]

        for pattern in OFFICE_RES:
            m = pattern.match(core)
            if m:
                return [(_clean_subject(m["subj"]), "person", "office_location",
                         m["place"].strip(), BASE_CONFIDENCE, False)]

        m = TEAM_RE.match(core)
        if m:
            team, dept = m["team"].strip(), m["dept"]
            value = f"{dept.strip()}/{team}" if dept else team
            return [(_clean_subject(m["subj"]), "person", "works_in", value,
                     BASE_CONFIDENCE, False)]

        m = DEPARTMENT_RE.match(core)
        if m:
            return [(_clean_subject(m["subj"]), "person", "works_in", m["dept"].strip(),
                     BASE_CONFIDENCE, False)]

        m = SPEAKS_RE.match(core)
        if m:
            languages = [p.strip() for p in re.split(r",|\band\b|&", m["langs"]) if p.strip()]
            return [(_clean_subject(m["subj"]), "person", "speaks_language", language,
                     BASE_CONFIDENCE, False) for language in languages]

        m = BORN_RE.match(core)
        if m:
            return [(_clean_subject(m["subj"]), "person", "born_in", m["place"].strip(),
                     BASE_CONFIDENCE, False)]

        m = GENERIC_RE.match(core)
        if m:
            return [(_clean_subject(m["subj"]), "thing", slugify(m["attr"]), m["val"].strip(),
                     GENERIC_CONFIDENCE, False)]
        return []
