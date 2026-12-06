"""Time handling.

Convention: every datetime stored or compared inside MemoryMesh is a naive
datetime in UTC. Validity windows are half-open: [valid_from, valid_to).
A valid_to of None means "still valid".
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def to_naive_utc(value: datetime | date | str | None) -> datetime | None:
    """Coerce a datetime, date or ISO string to a naive UTC datetime."""
    if value is None:
        return None
    if isinstance(value, str):
        text = value.strip()
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        value = datetime.fromisoformat(text)
    if isinstance(value, datetime):
        if value.tzinfo is not None:
            value = value.astimezone(timezone.utc).replace(tzinfo=None)
        return value
    return datetime(value.year, value.month, value.day)


class Clock:
    """Source of "now". Injected everywhere so tests and the demo can control time."""

    def now(self) -> datetime:
        return utcnow()


class FixedClock(Clock):
    def __init__(self, at: datetime | date | str):
        self._at = to_naive_utc(at)

    def now(self) -> datetime:
        return self._at

    def set(self, at: datetime | date | str) -> None:
        self._at = to_naive_utc(at)


def contains(valid_from: datetime, valid_to: datetime | None, at: datetime) -> bool:
    """True if the half-open window [valid_from, valid_to) contains `at`."""
    return valid_from <= at and (valid_to is None or at < valid_to)


def overlaps(
    a_from: datetime, a_to: datetime | None, b_from: datetime, b_to: datetime | None
) -> bool:
    """True if two half-open windows share any instant."""
    return (a_to is None or b_from < a_to) and (b_to is None or a_from < b_to)


# --- natural-language date expressions -------------------------------------

MONTHS = {
    "january": 1, "jan": 1, "february": 2, "feb": 2, "march": 3, "mar": 3,
    "april": 4, "apr": 4, "may": 5, "june": 6, "jun": 6, "july": 7, "jul": 7,
    "august": 8, "aug": 8, "september": 9, "sep": 9, "sept": 9, "october": 10,
    "oct": 10, "november": 11, "nov": 11, "december": 12, "dec": 12,
}
_MONTH_RE = "|".join(sorted(MONTHS, key=len, reverse=True))

# Ordered from most to least specific. Each pattern is matched with re.search.
DATE_PATTERNS = [
    ("iso", r"(?P<y>\d{4})-(?P<m>\d{1,2})-(?P<d>\d{1,2})"),
    ("mdy", rf"(?P<mon>{_MONTH_RE})\.?\s+(?P<d>\d{{1,2}})(?:st|nd|rd|th)?,?\s+(?P<y>\d{{4}})"),
    ("dmy", rf"(?P<d>\d{{1,2}})(?:st|nd|rd|th)?\s+(?P<mon>{_MONTH_RE})\.?,?\s+(?P<y>\d{{4}})"),
    ("my", rf"(?P<mon>{_MONTH_RE})\.?,?\s+(?P<y>\d{{4}})"),
    ("md", rf"(?P<mon>{_MONTH_RE})\.?\s+(?P<d>\d{{1,2}})(?:st|nd|rd|th)?\b"),
    ("m", rf"\b(?P<mon>{_MONTH_RE})\b"),
    ("y", r"\b(?P<y>(?:19|20)\d{2})\b"),
]
DATE_EXPR_RE = "(?:" + "|".join(
    re.sub(r"\?P<\w+>", "?:", pattern) for _, pattern in DATE_PATTERNS
) + ")"


@dataclass(frozen=True)
class DateSpan:
    """A date expression resolved to a half-open span, e.g. "April 2025"."""

    start: datetime
    end: datetime
    granularity: str  # day | month | year


def _month_span(year: int, month: int) -> tuple[datetime, datetime]:
    start = datetime(year, month, 1)
    end = datetime(year + 1, 1, 1) if month == 12 else datetime(year, month + 1, 1)
    return start, end


def parse_date_expr(text: str, reference: datetime | None = None) -> DateSpan | None:
    """Find the first date expression in `text`.

    Missing years are taken from `reference` (default: now).
    """
    ref_year = (reference or utcnow()).year
    lowered = text.lower()
    for kind, pattern in DATE_PATTERNS:
        match = re.search(pattern, lowered)
        if not match:
            continue
        groups = match.groupdict()
        year = int(groups["y"]) if groups.get("y") else ref_year
        try:
            if kind in ("iso", "mdy", "dmy", "md"):
                month = int(groups["m"]) if kind == "iso" else MONTHS[groups["mon"]]
                start = datetime(year, month, int(groups["d"]))
                return DateSpan(start, start + timedelta(days=1), "day")
            if kind in ("my", "m"):
                start, end = _month_span(year, MONTHS[groups["mon"]])
                return DateSpan(start, end, "month")
            return DateSpan(datetime(year, 1, 1), datetime(year + 1, 1, 1), "year")
        except ValueError:
            continue
    return None


def fmt(value: datetime | None) -> str:
    """Short display form: date only when the time is midnight."""
    if value is None:
        return "now"
    if value.hour == 0 and value.minute == 0 and value.second == 0:
        return value.strftime("%Y-%m-%d")
    return value.strftime("%Y-%m-%d %H:%M")
