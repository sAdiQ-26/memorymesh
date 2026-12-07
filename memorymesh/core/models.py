"""SQLAlchemy 2.0 data model.

Design notes:
- Claims are never hard-deleted. A claim that stops being believed gets a
  status and (for supersession) a closed validity window.
- `claims` holds the current state of each claim. Every change to a claim's
  mutable fields also appends a row to `claim_revisions`, which is what makes
  record-time ("what did we believe on date X") queries exact.
- `edges` is the persistent source the in-memory networkx graph is rebuilt from.
- Only portable column types are used, so swapping SQLite for Postgres is a
  connection-string change.
"""

from __future__ import annotations

import json
from datetime import datetime
from enum import Enum

from sqlalchemy import JSON, Boolean, DateTime, Float, ForeignKey, Integer, String, Text
from sqlalchemy import UniqueConstraint
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    pass


class ClaimStatus(str, Enum):
    ACTIVE = "active"          # believed; the current value if its window is open
    SUPERSEDED = "superseded"  # was true, replaced by a later value
    REFINED = "refined"        # still true, but a more specific claim exists
    CONTESTED = "contested"    # in an unresolved contradiction
    REJECTED = "rejected"      # never believed; kept with a reason
    RETRACTED = "retracted"    # believed once, then withdrawn


# Statuses that count as "the system believes this held during its window".
BELIEVED = (
    ClaimStatus.ACTIVE.value, ClaimStatus.SUPERSEDED.value,
    ClaimStatus.REFINED.value, ClaimStatus.CONTESTED.value,
)


class SourceKind(str, Enum):
    USER_STATEMENT = "user_statement"
    DOCUMENT = "document"
    LOG = "log"
    API = "api"
    AGENT_INFERENCE = "agent_inference"
    HEARSAY = "hearsay"


DEFAULT_RELIABILITY = {
    SourceKind.USER_STATEMENT.value: 0.8,
    SourceKind.DOCUMENT.value: 0.75,
    SourceKind.LOG.value: 0.9,
    SourceKind.API.value: 0.9,
    SourceKind.AGENT_INFERENCE.value: 0.5,
    SourceKind.HEARSAY.value: 0.2,
}


class EdgeType(str, Enum):
    SUPERSEDES = "SUPERSEDES"        # claim -> the claim it replaced
    REFINES = "REFINES"              # claim -> the less specific claim
    CONTRADICTS = "CONTRADICTS"      # claim -> the claim it conflicts with
    COEXISTS_WITH = "COEXISTS_WITH"  # claim -> a compatible sibling claim
    DEPENDS_ON = "DEPENDS_ON"        # claim -> the claim its validity rests on
    DERIVED_FROM = "DERIVED_FROM"    # claim -> the claim it was produced from
    SUPPORTS = "SUPPORTS"            # source -> claim (provenance)
    ABOUT = "ABOUT"                  # claim -> entity


class Action(str, Enum):
    # Outcomes of ingesting a statement
    ADD = "ADD"
    CORROBORATE = "CORROBORATE"
    SUPERSEDE = "SUPERSEDE"
    RETROACTIVE_INSERT = "RETROACTIVE_INSERT"
    REFINE = "REFINE"
    COEXIST = "COEXIST"
    CONTRADICT = "CONTRADICT"
    REJECT = "REJECT"
    UNPARSED = "UNPARSED"
    END = "END"  # a negated statement: closes a believed claim, or is logged with no change
    # Follow-on state changes, also written to the decision log
    MARK_STALE = "MARK_STALE"
    CLEAR_STALE = "CLEAR_STALE"
    RESOLVE = "RESOLVE"


class ConflictStatus(str, Enum):
    OPEN = "open"
    RESOLVED = "resolved"


def context_key(context: dict | None) -> str:
    """Canonical string form of a context dict; "" for no context."""
    if not context:
        return ""
    cleaned = {str(k).strip().lower(): str(v).strip().lower() for k, v in context.items()}
    return json.dumps(cleaned, sort_keys=True, separators=(",", ":"))


class Entity(Base):
    __tablename__ = "entities"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    canonical_name: Mapped[str] = mapped_column(String(255), unique=True)
    name_key: Mapped[str] = mapped_column(String(255), index=True)
    type: Mapped[str] = mapped_column(String(64), default="thing")
    aliases: Mapped[list] = mapped_column(JSON, default=list)
    exists_from: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime)


class Source(Base):
    __tablename__ = "sources"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(255), unique=True)
    kind: Mapped[str] = mapped_column(String(32), default=SourceKind.USER_STATEMENT.value)
    reliability: Mapped[float] = mapped_column(Float, default=0.8)
    ref: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    timestamp: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class Claim(Base):
    __tablename__ = "claims"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    subject_entity_id: Mapped[int] = mapped_column(ForeignKey("entities.id"), index=True)
    predicate: Mapped[str] = mapped_column(String(128), index=True)
    object_value: Mapped[str] = mapped_column(String(1024))
    object_type: Mapped[str] = mapped_column(String(32))
    raw_text: Mapped[str] = mapped_column(Text)
    context: Mapped[dict] = mapped_column(JSON, default=dict)
    context_key: Mapped[str] = mapped_column(String(512), default="", index=True)

    # Valid time: when the fact held in the world. Half-open [valid_from, valid_to).
    valid_from: Mapped[datetime] = mapped_column(DateTime, index=True)
    valid_to: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # Record time: when the system learned it / stopped believing it.
    recorded_at: Mapped[datetime] = mapped_column(DateTime, index=True)
    retracted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    status: Mapped[str] = mapped_column(String(16), default=ClaimStatus.ACTIVE.value, index=True)
    is_stale: Mapped[bool] = mapped_column(Boolean, default=False)
    stale_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    rejection_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    confidence: Mapped[float] = mapped_column(Float, default=0.0)

    source_id: Mapped[int] = mapped_column(ForeignKey("sources.id"))
    supersedes_id: Mapped[int | None] = mapped_column(ForeignKey("claims.id"), nullable=True)
    superseded_by_id: Mapped[int | None] = mapped_column(ForeignKey("claims.id"), nullable=True)
    refines_id: Mapped[int | None] = mapped_column(ForeignKey("claims.id"), nullable=True)

    subject: Mapped[Entity] = relationship(Entity, lazy="joined")
    source: Mapped[Source] = relationship(Source, lazy="joined")
    evidence: Mapped[list["ClaimEvidence"]] = relationship(
        back_populates="claim", order_by="ClaimEvidence.id", lazy="selectin"
    )

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return (f"<Claim {self.id} {self.predicate}={self.object_value!r} "
                f"{self.status} [{self.valid_from}, {self.valid_to})>")


class ClaimEvidence(Base):
    """One source's support for a claim. A claim has one row per supporting statement."""

    __tablename__ = "claim_evidence"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    claim_id: Mapped[int] = mapped_column(ForeignKey("claims.id"), index=True)
    source_id: Mapped[int] = mapped_column(ForeignKey("sources.id"))
    raw_text: Mapped[str] = mapped_column(Text)
    extraction_confidence: Mapped[float] = mapped_column(Float)
    event_time: Mapped[datetime] = mapped_column(DateTime)
    recorded_at: Mapped[datetime] = mapped_column(DateTime)
    # How the claim was read from the text (v2). Nullable so that databases created
    # before v2 can gain these columns (see core/db.py); NULL means "not recorded".
    extraction_method: Mapped[str | None] = mapped_column(String(16), nullable=True)
    hedged: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=False)
    span_start: Mapped[int | None] = mapped_column(Integer, nullable=True)
    span_end: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # The reference of the message this evidence came from (item 5e). A source is reused
    # by name, so its own `ref` and `timestamp` are only those of its first message.
    source_ref: Mapped[str | None] = mapped_column(String(1024), nullable=True)

    claim: Mapped[Claim] = relationship(back_populates="evidence")
    source: Mapped[Source] = relationship(Source, lazy="joined")


class ClaimRevision(Base):
    """Append-only snapshot of a claim's mutable fields after each change."""

    __tablename__ = "claim_revisions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    claim_id: Mapped[int] = mapped_column(ForeignKey("claims.id"), index=True)
    valid_from: Mapped[datetime] = mapped_column(DateTime)
    valid_to: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    status: Mapped[str] = mapped_column(String(16))
    confidence: Mapped[float] = mapped_column(Float)
    is_stale: Mapped[bool] = mapped_column(Boolean, default=False)
    stale_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    recorded_at: Mapped[datetime] = mapped_column(DateTime, index=True)
    decision_id: Mapped[int | None] = mapped_column(ForeignKey("decision_log.id"), nullable=True)


class Edge(Base):
    __tablename__ = "edges"
    __table_args__ = (
        UniqueConstraint("type", "src_kind", "src_id", "dst_kind", "dst_id", name="uq_edge"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    type: Mapped[str] = mapped_column(String(32), index=True)
    src_kind: Mapped[str] = mapped_column(String(16))  # claim | entity | source
    src_id: Mapped[int] = mapped_column(Integer)
    dst_kind: Mapped[str] = mapped_column(String(16))
    dst_id: Mapped[int] = mapped_column(Integer)
    decision_id: Mapped[int | None] = mapped_column(ForeignKey("decision_log.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime)


class Conflict(Base):
    """An unresolved (or resolved) contradiction between two claims."""

    __tablename__ = "conflicts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    claim_a_id: Mapped[int] = mapped_column(ForeignKey("claims.id"), index=True)  # existing claim
    claim_b_id: Mapped[int] = mapped_column(ForeignKey("claims.id"), index=True)  # incoming claim
    status: Mapped[str] = mapped_column(String(16), default=ConflictStatus.OPEN.value, index=True)
    prior_status_a: Mapped[str] = mapped_column(String(16))
    resolution: Mapped[str | None] = mapped_column(String(32), nullable=True)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    detected_at: Mapped[datetime] = mapped_column(DateTime)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    decision_id: Mapped[int | None] = mapped_column(ForeignKey("decision_log.id"), nullable=True)


class Dependency(Base):
    """A condition a claim's validity rests on.

    Example: claim "Server A supports legacy-auth-lib" depends on
    (Server A, uses_python_version) <= 3.11.
    """

    __tablename__ = "dependencies"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    claim_id: Mapped[int] = mapped_column(ForeignKey("claims.id"), index=True)
    on_entity_id: Mapped[int] = mapped_column(ForeignKey("entities.id"), index=True)
    on_predicate: Mapped[str] = mapped_column(String(128))
    operator: Mapped[str] = mapped_column(String(4))
    value: Mapped[str] = mapped_column(String(255))
    created_at: Mapped[datetime] = mapped_column(DateTime)


class DecisionLog(Base):
    """Audit trail. Every state change to any claim writes one row here."""

    __tablename__ = "decision_log"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    action: Mapped[str] = mapped_column(String(32), index=True)
    rule: Mapped[str] = mapped_column(String(64))
    reason: Mapped[str] = mapped_column(Text)
    input_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    source_id: Mapped[int | None] = mapped_column(ForeignKey("sources.id"), nullable=True)
    new_claim_id: Mapped[int | None] = mapped_column(ForeignKey("claims.id"), nullable=True)
    affected_claim_ids: Mapped[list] = mapped_column(JSON, default=list)
    confidence_before: Mapped[dict] = mapped_column(JSON, default=dict)
    confidence_after: Mapped[dict] = mapped_column(JSON, default=dict)
    recorded_at: Mapped[datetime] = mapped_column(DateTime, index=True)
    # For an UNPARSED segment: everything the ingest call said about it besides the text
    # (scope, message time and ref, event time, valid_to, record time, conditions), so a
    # retry restores it (audit fix 3). Nullable; added to older databases by init_db.
    envelope: Mapped[dict | None] = mapped_column(JSON, nullable=True)
