"""M1: data model, database and predicate registry."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest
from sqlalchemy import inspect, select

from memorymesh.core.models import (
    Claim, ClaimEvidence, ClaimStatus, Entity, Source, context_key,
)
from memorymesh.core.predicates import (
    REGISTRY, Cardinality, ValueRelation, ValueType, normalize_value, satisfies,
    value_relation,
)
from memorymesh.core.timeutil import (
    FixedClock, contains, overlaps, parse_date_expr, to_naive_utc,
)


def test_all_tables_are_created(engine):
    tables = set(inspect(engine).get_table_names())
    assert tables == {
        "entities", "sources", "claims", "claim_evidence", "claim_revisions",
        "edges", "conflicts", "dependencies", "decision_log",
    }


def test_claim_round_trip_with_evidence(session):
    now = datetime(2025, 1, 15)
    entity = Entity(canonical_name="Server A", name_key="servera", type="system",
                    aliases=["srv-a"], created_at=now)
    source = Source(name="ops wiki", kind="document", reliability=0.8)
    session.add_all([entity, source])
    session.flush()
    claim = Claim(
        subject_entity_id=entity.id, predicate="uses_python_version", object_value="3.10",
        object_type="version", raw_text="Server A uses Python 3.10.",
        context={"environment": "production"},
        context_key=context_key({"environment": "production"}),
        valid_from=now, recorded_at=now, confidence=0.76, source_id=source.id,
    )
    session.add(claim)
    session.flush()
    session.add(ClaimEvidence(claim_id=claim.id, source_id=source.id, raw_text=claim.raw_text,
                              extraction_confidence=0.95, event_time=now, recorded_at=now))
    session.commit()
    session.expire_all()

    loaded = session.scalars(select(Claim)).one()
    assert loaded.status == ClaimStatus.ACTIVE.value
    assert loaded.valid_to is None and loaded.retracted_at is None
    assert loaded.is_stale is False
    assert loaded.subject.canonical_name == "Server A"
    assert loaded.subject.aliases == ["srv-a"]
    assert loaded.context == {"environment": "production"}
    assert [e.source.name for e in loaded.evidence] == ["ops wiki"]


def test_context_key_is_canonical():
    assert context_key(None) == "" and context_key({}) == ""
    assert context_key({"Region": "EU", "environment": "Staging"}) == context_key(
        {"environment": "staging", "region": "eu"}
    )
    assert context_key({"environment": "staging"}) != context_key({"environment": "production"})


# --- predicate registry -----------------------------------------------------

def test_registry_declares_cardinality_and_time_variation():
    python = REGISTRY.get("uses_python_version")
    assert python.cardinality == Cardinality.SINGLE and python.time_varying
    assert python.half_life_days == 365 and python.value_type == ValueType.VERSION

    languages = REGISTRY.get("speaks_language")
    assert languages.cardinality == Cardinality.MULTI and not languages.time_varying
    assert languages.half_life_days is None

    born = REGISTRY.get("born_in")
    assert born.single_valued and not born.time_varying


def test_unknown_predicate_gets_conservative_default():
    spec = REGISTRY.get("favourite_colour")
    assert spec.cardinality == Cardinality.MULTI
    assert not spec.time_varying and spec.half_life_days is None
    assert not spec.registered


def test_canonical_resolves_names_and_aliases():
    assert REGISTRY.canonical("uses_python_version") == "uses_python_version"
    assert REGISTRY.canonical("Runs Python Version") == "uses_python_version"
    assert REGISTRY.canonical("based_in") == "office_location"
    assert REGISTRY.canonical("favourite colour") == "favourite_colour"


# --- value semantics --------------------------------------------------------

@pytest.mark.parametrize("raw, expected", [
    ("Py 3.12", "3.12"), ("Python 3.12.4.", "3.12.4"), ("v16", "16"), ("3.10", "3.10"),
])
def test_normalize_version(raw, expected):
    assert normalize_value(ValueType.VERSION, raw) == expected


def test_normalize_org_path_and_string():
    assert normalize_value(ValueType.ORG_PATH, " Engineering / Platform ") == "Engineering/Platform"
    assert normalize_value(ValueType.STRING, "  Berlin  office. ") == "Berlin office"


@pytest.mark.parametrize("new, old, expected", [
    ("3.12", "3.12", ValueRelation.SAME),
    ("3.12.4", "3", ValueRelation.NEW_MORE_SPECIFIC),
    ("3", "3.12.4", ValueRelation.OLD_MORE_SPECIFIC),
    ("3.12", "3.10", ValueRelation.DIFFERENT),
    ("3.1", "3.10", ValueRelation.DIFFERENT),
])
def test_version_relation(new, old, expected):
    assert value_relation(ValueType.VERSION, new, old) == expected


def test_org_path_and_string_relation():
    assert value_relation(ValueType.ORG_PATH, "engineering/platform", "Engineering") == (
        ValueRelation.NEW_MORE_SPECIFIC)
    assert value_relation(ValueType.ORG_PATH, "Sales", "Engineering") == ValueRelation.DIFFERENT
    assert value_relation(ValueType.STRING, "berlin", "Berlin") == ValueRelation.SAME
    # Plain strings have no notion of specificity.
    assert value_relation(ValueType.STRING, "Berlin Mitte", "Berlin") == ValueRelation.DIFFERENT


@pytest.mark.parametrize("actual, op, required, expected", [
    ("3.10", "<=", "3.11", True),
    ("3.11.4", "<=", "3.11", True),   # compared at the precision of the requirement
    ("3.12", "<=", "3.11", False),
    ("3.12", "≥", "3.11", True),
    ("3", ">=", "3.11", False),
    ("3.11", "=", "3.11", True),
])
def test_satisfies_versions(actual, op, required, expected):
    assert satisfies(ValueType.VERSION, actual, op, required) is expected


def test_satisfies_strings_only_support_equality():
    assert satisfies(ValueType.STRING, "berlin", "==", "Berlin")
    assert satisfies(ValueType.STRING, "Munich", "!=", "Berlin")
    with pytest.raises(ValueError):
        satisfies(ValueType.STRING, "a", "<", "b")


# --- time helpers -----------------------------------------------------------

def test_to_naive_utc_converts_timezones_and_dates():
    aware = datetime(2025, 6, 1, 12, 0, tzinfo=timezone.utc)
    assert to_naive_utc(aware) == datetime(2025, 6, 1, 12, 0)
    assert to_naive_utc("2025-06-01T05:30:00+05:30") == datetime(2025, 6, 1, 0, 0)
    assert to_naive_utc("2025-06-01") == datetime(2025, 6, 1)
    assert to_naive_utc(None) is None


def test_windows_are_half_open():
    start, end = datetime(2025, 1, 1), datetime(2025, 6, 1)
    assert contains(start, end, start)
    assert not contains(start, end, end)
    assert contains(start, None, datetime(2030, 1, 1))
    assert not overlaps(start, end, end, None)
    assert overlaps(start, None, datetime(2025, 3, 1), datetime(2025, 4, 1))


@pytest.mark.parametrize("text, start, end, granularity", [
    ("in April 2025", datetime(2025, 4, 1), datetime(2025, 5, 1), "month"),
    ("on May 1, 2025", datetime(2025, 5, 1), datetime(2025, 5, 2), "day"),
    ("on 2025-05-01", datetime(2025, 5, 1), datetime(2025, 5, 2), "day"),
    ("as of 3 March 2025", datetime(2025, 3, 3), datetime(2025, 3, 4), "day"),
    ("in December 2025", datetime(2025, 12, 1), datetime(2026, 1, 1), "month"),
    ("back in 2024", datetime(2024, 1, 1), datetime(2025, 1, 1), "year"),
])
def test_parse_date_expr(text, start, end, granularity):
    span = parse_date_expr(text)
    assert (span.start, span.end, span.granularity) == (start, end, granularity)


def test_parse_date_expr_uses_reference_year_and_handles_no_date():
    span = parse_date_expr("on May 1", reference=datetime(2025, 9, 1))
    assert span.start == datetime(2025, 5, 1)
    assert parse_date_expr("Server A uses Python") is None


def test_fixed_clock():
    clock = FixedClock("2025-09-01")
    assert clock.now() == datetime(2025, 9, 1)
    clock.set(datetime(2025, 10, 1))
    assert clock.now() == datetime(2025, 10, 1)


def test_init_db_adds_new_nullable_columns_to_an_older_database(tmp_path):
    """A pre-v2 database lacks the claim_evidence columns added in item 3."""
    from sqlalchemy import text

    from memorymesh.core.db import add_missing_columns, init_db, make_engine

    engine = make_engine(f"sqlite:///{tmp_path / 'old.db'}")
    init_db(engine)
    with engine.begin() as conn:  # rebuild claim_evidence as an older version made it
        conn.execute(text("DROP TABLE claim_evidence"))
        conn.execute(text(
            "CREATE TABLE claim_evidence (id INTEGER PRIMARY KEY, claim_id INTEGER NOT NULL, "
            "source_id INTEGER NOT NULL, raw_text TEXT, extraction_confidence FLOAT, "
            "event_time DATETIME, recorded_at DATETIME)"))
        conn.execute(text("INSERT INTO claim_evidence (claim_id, source_id, raw_text) "
                          "VALUES (1, 1, 'kept')"))
    init_db(engine)
    columns = {c["name"] for c in inspect(engine).get_columns("claim_evidence")}
    assert {"extraction_method", "hedged", "span_start", "span_end", "source_ref"} <= columns
    with engine.connect() as conn:
        assert conn.execute(text("SELECT raw_text FROM claim_evidence")).scalar() == "kept"
    assert add_missing_columns(engine) == []  # a second run changes nothing
    engine.dispose()


def test_init_db_adds_the_retry_envelope_column_to_an_older_decision_log(tmp_path):
    """Audit fix 3: decision_log.envelope is added to a database made before it."""
    from sqlalchemy import text

    from memorymesh.core.db import init_db, make_engine

    engine = make_engine(f"sqlite:///{tmp_path / 'old.db'}")
    init_db(engine)
    with engine.begin() as conn:
        conn.execute(text("ALTER TABLE decision_log DROP COLUMN envelope"))
    assert "envelope" not in {c["name"] for c in inspect(engine).get_columns("decision_log")}
    init_db(engine)
    assert "envelope" in {c["name"] for c in inspect(engine).get_columns("decision_log")}
    engine.dispose()

