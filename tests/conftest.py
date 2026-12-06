from __future__ import annotations

import pytest
from sqlalchemy import select

from memorymesh.core.db import init_db, make_engine, make_session_factory
from memorymesh.core.models import BELIEVED, Claim, Entity
from memorymesh.core.timeutil import FixedClock, fmt
from memorymesh.engine.pipeline import IngestionPipeline, SourceInput

# Sources used across the tests. Strength of a clean statement = reliability x 0.95.
SOURCES = {
    "wiki": SourceInput("ops wiki", "document", 0.8),            # 0.76
    "log": SourceInput("deploy log", "log", 0.9),                # 0.855
    "monitor": SourceInput("monitoring agent", "api", 0.85),     # 0.8075
    "hr": SourceInput("hr system", "api", 0.85),                 # 0.8075
    "directory": SourceInput("office directory", "document", 0.85),
    "bot": SourceInput("inference bot", "agent_inference", 0.5),  # 0.475
    "rumor": SourceInput("slack rumor", "hearsay", 0.2),         # 0.19, or 0.12 if hedged
}


@pytest.fixture()
def engine():
    engine = make_engine("sqlite://")
    init_db(engine)
    yield engine
    engine.dispose()


@pytest.fixture()
def session(engine):
    factory = make_session_factory(engine)
    with factory() as session:
        yield session


@pytest.fixture()
def clock():
    return FixedClock("2025-09-01")


@pytest.fixture()
def pipeline(session, clock):
    return IngestionPipeline(session, clock=clock)


@pytest.fixture()
def ingest(pipeline):
    """ingest(text, source_key, when) -> the first IngestResult.

    `when` sets both the event time and the record time unless recorded_at is given.
    """
    def _ingest(text, source="wiki", when=None, **kwargs):
        kwargs.setdefault("recorded_at", when)
        return pipeline.ingest(text, SOURCES[source], event_time=when, **kwargs)[0]

    return _ingest


@pytest.fixture()
def timeline(session):
    """timeline(subject, predicate) -> [(value, from, to, status)] for believed claims."""
    def _timeline(subject="Server A", predicate="uses_python_version", context_key=None):
        query = (
            select(Claim).join(Entity, Claim.subject_entity_id == Entity.id)
            .where(Entity.canonical_name == subject, Claim.predicate == predicate,
                   Claim.status.in_(BELIEVED))
            .order_by(Claim.valid_from, Claim.id)
        )
        if context_key is not None:
            query = query.where(Claim.context_key == context_key)
        return [(c.object_value, fmt(c.valid_from), fmt(c.valid_to), c.status)
                for c in session.scalars(query)]

    return _timeline
