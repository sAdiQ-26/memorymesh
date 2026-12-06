"""Database engine and session setup.

SQLite by default. Set MEMORYMESH_DB_URL to any SQLAlchemy URL (for example a
Postgres URL) to use a different database; no model code depends on SQLite.
"""

from __future__ import annotations

import os

from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from memorymesh.core.models import Base

DEFAULT_DB_URL = "sqlite:///memorymesh.db"


def make_engine(url: str | None = None) -> Engine:
    url = url or os.environ.get("MEMORYMESH_DB_URL", DEFAULT_DB_URL)
    if url.startswith("sqlite"):
        kwargs: dict = {"connect_args": {"check_same_thread": False}}
        if url in ("sqlite://", "sqlite:///:memory:"):
            # One shared connection, so an in-memory database survives across sessions.
            kwargs["poolclass"] = StaticPool
        return create_engine(url, **kwargs)
    return create_engine(url)


def init_db(engine: Engine) -> None:
    Base.metadata.create_all(engine)


def reset_db(engine: Engine) -> None:
    """Drop and recreate every table. Used by tests and the demo only."""
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)


def make_session_factory(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(bind=engine, expire_on_commit=False, autoflush=True)
