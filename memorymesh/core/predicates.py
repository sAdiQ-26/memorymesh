"""Predicate registry and value semantics.

The registry tells the conflict engine how a predicate behaves:
- cardinality: "single" (one value at a time, e.g. a Python version) or
  "multi" (several values can hold at once, e.g. spoken languages)
- time_varying: whether the value is expected to change over time
- half_life_days: confidence decay half-life applied at query time

Unknown predicates default to multi-valued and not time-varying, so the
system never auto-supersedes on a predicate it does not understand.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import Enum


class Cardinality(str, Enum):
    SINGLE = "single"
    MULTI = "multi"


class ValueType(str, Enum):
    VERSION = "version"    # dotted numbers; "3" is less specific than "3.12"
    ORG_PATH = "org_path"  # "/"-separated path; "Engineering" < "Engineering/Platform"
    STRING = "string"      # compared case-insensitively, no notion of specificity


class ValueRelation(str, Enum):
    SAME = "same"
    NEW_MORE_SPECIFIC = "new_more_specific"
    OLD_MORE_SPECIFIC = "old_more_specific"
    DIFFERENT = "different"


@dataclass(frozen=True)
class PredicateSpec:
    name: str
    cardinality: Cardinality
    time_varying: bool
    half_life_days: float | None
    value_type: ValueType
    description: str = ""
    aliases: tuple[str, ...] = ()
    keywords: tuple[str, ...] = ()  # used by the rule-based query parser
    registered: bool = True

    @property
    def single_valued(self) -> bool:
        return self.cardinality == Cardinality.SINGLE


def _version_predicate(product: str, *keywords: str) -> PredicateSpec:
    return PredicateSpec(
        name=f"uses_{product}_version",
        cardinality=Cardinality.SINGLE,
        time_varying=True,
        half_life_days=365,
        value_type=ValueType.VERSION,
        description=f"{product} version a system runs",
        aliases=(f"runs_{product}_version", f"{product}_version", f"has_{product}_version"),
        keywords=keywords,
    )


# Versions of any product use the predicate uses_<product>_version (Decision 49). Python,
# Postgres and Node have specs below; any other product gets the same kind of spec from
# `PredicateRegistry.get`. These are only other spellings of a product's name.
PRODUCT_ALIASES = {
    "py": "python", "postgresql": "postgres", "pg": "postgres",
    "nodejs": "node", "node.js": "node", "node_js": "node",
}
VERSION_PREDICATE_RE = re.compile(r"uses_(?P<product>[a-z0-9]+(?:_[a-z0-9]+)*)_version")


def product_key(name: str) -> str:
    """The product part of a version predicate: "MySQL" -> "mysql", "pg" -> "postgres"."""
    text = name.strip().lower()
    key = slugify(text)
    return PRODUCT_ALIASES.get(text, PRODUCT_ALIASES.get(key, key))


def version_predicate(product: str) -> str:
    """"MySQL" -> "uses_mysql_version"."""
    return f"uses_{product_key(product)}_version"


DEFAULT_SPECS: tuple[PredicateSpec, ...] = (
    _version_predicate("python", "python", "py"),
    _version_predicate("postgres", "postgres", "postgresql", "pg"),
    _version_predicate("node", "node", "nodejs", "node.js"),
    PredicateSpec(
        "lives_in", Cardinality.SINGLE, True, 730, ValueType.STRING,
        "city or place a person lives in",
        aliases=("residence", "home", "home_city", "resides_in", "city_of_residence"),
        keywords=("live", "lives", "living", "reside", "resides", "residence", "home"),
    ),
    PredicateSpec(
        "works_at", Cardinality.SINGLE, True, 730, ValueType.STRING,
        "company or organisation a person works for",
        aliases=("employer", "works_for", "employed_by", "employed_at", "company"),
        keywords=("employer", "employed", "company", "job"),
    ),
    PredicateSpec(
        "prefers", Cardinality.SINGLE, True, 365, ValueType.STRING,
        "what a person prefers; one value per use (context 'use', e.g. use=frontend)",
        aliases=("preference", "preferred", "likes"),
        keywords=("prefer", "prefers", "preferred", "preference", "preferences",
                  "favourite", "favorite"),
    ),
    PredicateSpec(
        "office_location", Cardinality.SINGLE, True, 730, ValueType.STRING,
        "office a person, team or system is based in",
        aliases=("based_in", "office", "located_in", "works_from"),
        keywords=("office", "based", "located", "location"),
    ),
    PredicateSpec(
        "works_in", Cardinality.SINGLE, True, 730, ValueType.ORG_PATH,
        "organisational unit a person works in",
        aliases=("department", "team", "member_of", "works_on_team"),
        keywords=("team", "department", "work", "works", "working", "org"),
    ),
    PredicateSpec(
        "supports_library", Cardinality.MULTI, True, 365, ValueType.STRING,
        "library a system supports",
        aliases=("supports", "compatible_with"),
        keywords=("library", "libraries", "support", "supports"),
    ),
    PredicateSpec(
        "speaks_language", Cardinality.MULTI, False, None, ValueType.STRING,
        "language a person speaks",
        aliases=("speaks", "language"),
        keywords=("speak", "speaks", "language", "languages"),
    ),
    PredicateSpec(
        "born_in", Cardinality.SINGLE, False, None, ValueType.STRING,
        "place a person was born",
        aliases=("birthplace", "place_of_birth"),
        keywords=("born", "birthplace"),
    ),
)


# Words that say nothing about which attribute a predicate name means.
GENERIC_PREDICATE_WORDS = frozenset({
    "use", "uses", "used", "run", "runs", "has", "have", "is", "the", "of", "in", "on", "at",
    "with", "version", "versions",
})


def _word_stem(word: str) -> str:
    return word[:-1] if len(word) > 3 and word.endswith("s") else word


def _same_word(a: str, b: str) -> bool:
    """Equal after dropping a plural "s", or sharing a 5-letter prefix (supports/supported)."""
    a, b = _word_stem(a), _word_stem(b)
    return a == b or (len(a) >= 5 and len(b) >= 5 and a[:5] == b[:5])


def shares_distinctive_words(name: str, option: str) -> bool:
    """True if every distinctive word of `option` appears in `name`.

    "uses_python_versions" may match uses_python_version ("python" appears);
    "uses_ruby_version" may not match uses_node_version ("node" does not).
    """
    words = [w for w in re.split(r"[_\W]+", name.lower()) if w]
    needed = [w for w in re.split(r"[_\W]+", option.lower())
              if w and w not in GENERIC_PREDICATE_WORDS]
    return all(any(_same_word(n, w) for w in words) for n in needed)


class PredicateRegistry:
    def __init__(self, specs: tuple[PredicateSpec, ...] = DEFAULT_SPECS):
        self._specs: dict[str, PredicateSpec] = {}
        self._aliases: dict[str, str] = {}
        for spec in specs:
            self.register(spec)

    def register(self, spec: PredicateSpec) -> None:
        self._specs[spec.name] = spec
        for alias in spec.aliases:
            self._aliases[alias] = spec.name

    def names(self) -> list[str]:
        return list(self._specs)

    def specs(self) -> list[PredicateSpec]:
        return list(self._specs.values())

    def canonical(self, name: str, embedder=None, threshold: float = 0.72) -> str:
        """Map a predicate name to its registered form.

        Exact name, then alias, then a product version ("uses_pg_version" is postgres;
        never sent to the embedder), then (if an embedder is given) the most similar
        registered name or alias above `threshold`. Otherwise the name is kept.

        Only options whose distinctive words all appear in the name are
        considered (see `shares_distinctive_words`). Without that guard the
        lexical HashingEmbedder maps "uses_ruby_version" or "uses_go_version"
        onto uses_node_version (0.72-0.77). The threshold is tuned for
        HashingEmbedder; tests/test_predicate_matching.py pins the measured
        scores. A different embedder needs its own threshold.
        """
        key = slugify(name)
        if key in self._specs:
            return key
        if key in self._aliases:
            return self._aliases[key]
        version = VERSION_PREDICATE_RE.fullmatch(key)
        if version:  # one product's version is never another's ("uses_pg_version": postgres)
            return version_predicate(version["product"])
        if embedder is not None:
            options = [o for o in list(self._specs) + list(self._aliases)
                       if shares_distinctive_words(key, o)]
            best, score = embedder.most_similar(key.replace("_", " "),
                                                [o.replace("_", " ") for o in options])
            if best is not None and score >= threshold:
                option = options[best]
                return self._aliases.get(option, option)
        return key

    def get(self, name: str) -> PredicateSpec:
        """Spec for a predicate; a conservative default if it is not registered."""
        spec = self._specs.get(name)
        if spec is not None:
            return spec
        version = VERSION_PREDICATE_RE.fullmatch(name)
        if version:  # a product with no spec of its own: same rules as Python's version
            product = version["product"]
            return _version_predicate(product, product.replace("_", " "))
        return PredicateSpec(
            name=name, cardinality=Cardinality.MULTI, time_varying=False,
            half_life_days=None, value_type=ValueType.STRING,
            description="unregistered predicate", registered=False,
        )


REGISTRY = PredicateRegistry()


# --- value semantics --------------------------------------------------------

def slugify(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", text.strip().lower()).strip("_")


def normalize_value(value_type: ValueType, raw: str) -> str:
    """Canonical stored form of a value. "Py 3.12" -> "3.12" for versions."""
    text = re.sub(r"\s+", " ", str(raw)).strip().rstrip(".,;")
    if value_type == ValueType.VERSION:
        match = re.search(r"\d+(?:\.\d+)*", text)
        return match.group(0) if match else text
    if value_type == ValueType.ORG_PATH:
        parts = [p.strip() for p in re.split(r"\s*/\s*|\s*>\s*", text) if p.strip()]
        return "/".join(parts)
    return text


def _parts(value_type: ValueType, value: str) -> list[str]:
    if value_type == ValueType.VERSION:
        return value.split(".")
    if value_type == ValueType.ORG_PATH:
        return [p.casefold() for p in value.split("/")]
    return [value.casefold()]


def value_relation(value_type: ValueType, new: str, old: str) -> ValueRelation:
    """How a new value relates to an existing one.

    For versions and org paths, a value that extends another is "more
    specific" and compatible with it ("3" -> "3.12.4").
    """
    new_parts, old_parts = _parts(value_type, new), _parts(value_type, old)
    if new_parts == old_parts:
        return ValueRelation.SAME
    if value_type in (ValueType.VERSION, ValueType.ORG_PATH):
        if len(new_parts) > len(old_parts) and new_parts[: len(old_parts)] == old_parts:
            return ValueRelation.NEW_MORE_SPECIFIC
        if len(old_parts) > len(new_parts) and old_parts[: len(new_parts)] == new_parts:
            return ValueRelation.OLD_MORE_SPECIFIC
    return ValueRelation.DIFFERENT


def version_tuple(value: str) -> tuple[int, ...]:
    return tuple(int(p) for p in re.findall(r"\d+", value))


OPERATORS = ("<=", ">=", "==", "!=", "<", ">")
_OPERATOR_ALIASES = {"=": "==", "≤": "<=", "≥": ">=", "≠": "!="}


def normalize_operator(op: str) -> str:
    op = _OPERATOR_ALIASES.get(op.strip(), op.strip())
    if op not in OPERATORS:
        raise ValueError(f"unsupported operator: {op!r}")
    return op


def satisfies(value_type: ValueType, actual: str, op: str, required: str) -> bool:
    """Evaluate `actual <op> required`.

    Versions compare numerically at the precision of `required`, so 3.11.4
    satisfies "<= 3.11". Other value types support only == and !=.
    """
    op = normalize_operator(op)
    if value_type == ValueType.VERSION:
        need = version_tuple(required)
        have = version_tuple(actual)[: len(need)]
        have = have + (0,) * (len(need) - len(have))
        return {
            "<=": have <= need, ">=": have >= need, "==": have == need,
            "!=": have != need, "<": have < need, ">": have > need,
        }[op]
    same = value_relation(value_type, actual, required) == ValueRelation.SAME
    if op == "==":
        return same
    if op == "!=":
        return not same
    raise ValueError(f"operator {op!r} is only defined for version values")
