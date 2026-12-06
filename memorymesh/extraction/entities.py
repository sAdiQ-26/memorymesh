"""Entity resolution: map surface names ("server-a", "Server A") to one Entity."""

from __future__ import annotations

import re
import unicodedata
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from memorymesh.core.models import Entity
from memorymesh.core.timeutil import Clock, to_naive_utc


def name_key(name: str) -> str:
    """Normalised lookup key: case, spacing, punctuation and a leading "the" are ignored.

    Letters and digits of any script are kept ("München", "東京"); accents are
    not folded, so "Zürich" and "Zurich" stay distinct unless declared as aliases.
    """
    lowered = re.sub(r"^the\s+", "", unicodedata.normalize("NFKC", name).strip().casefold())
    return "".join(ch for ch in lowered if ch.isalnum())


class EntityResolver:
    def __init__(self, session: Session, clock: Clock | None = None):
        self.session = session
        self.clock = clock or Clock()

    def find(self, name: str) -> Entity | None:
        key = name_key(name)
        if not key:
            return None
        entity = self.session.scalars(select(Entity).where(Entity.name_key == key)).first()
        if entity is not None:
            return entity
        for candidate in self.session.scalars(select(Entity)):
            if any(name_key(alias) == key for alias in candidate.aliases or []):
                return candidate
        return None

    def resolve(self, name: str, type: str = "thing") -> Entity:
        """Find the entity a name refers to, creating it if it is new."""
        entity = self.find(name)
        if entity is not None:
            return entity
        entity = Entity(
            canonical_name=re.sub(r"\s+", " ", name).strip(), name_key=name_key(name),
            type=type, aliases=[], created_at=self.clock.now(),
        )
        self.session.add(entity)
        self.session.flush()
        return entity

    def upsert(
        self,
        name: str,
        type: str | None = None,
        aliases: list[str] | tuple[str, ...] = (),
        exists_from: datetime | str | None = None,
    ) -> Entity:
        """Declare an entity, or update the type, aliases and exists_from of an existing one."""
        entity = self.resolve(name, type or "thing")
        if type:
            entity.type = type
        known = {name_key(a) for a in entity.aliases or []} | {entity.name_key}
        merged = list(entity.aliases or [])
        for alias in aliases:
            if name_key(alias) not in known:
                merged.append(alias)
                known.add(name_key(alias))
        entity.aliases = merged  # reassigned so the JSON column is marked dirty
        if exists_from is not None:
            entity.exists_from = to_naive_utc(exists_from)
        self.session.flush()
        return entity
