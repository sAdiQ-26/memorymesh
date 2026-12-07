"""Pydantic v2 models for the API and for query results."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from memorymesh.core.models import SourceKind


class _Orm(BaseModel):
    model_config = ConfigDict(from_attributes=True)


# --- ingestion --------------------------------------------------------------

class SourceIn(BaseModel):
    name: str = Field(min_length=1)
    kind: SourceKind = SourceKind.USER_STATEMENT
    reliability: float | None = Field(default=None, ge=0, le=1)
    ref: str | None = None
    timestamp: datetime | None = None


class DependencyIn(BaseModel):
    predicate: str
    operator: str
    value: str
    entity: str | None = None  # default: the claim's own subject


class IngestRequest(BaseModel):
    text: str = Field(min_length=1)
    source: SourceIn
    event_time: datetime | None = None   # when the fact started to hold
    valid_to: datetime | None = None     # when it stopped holding, if known
    recorded_at: datetime | None = None  # when the system learned it; default now
    context: dict[str, str] = Field(default_factory=dict)
    depends_on: list[DependencyIn] = Field(default_factory=list)


class BatchIngestRequest(BaseModel):
    items: list[IngestRequest]


class DecisionOut(_Orm):
    id: int
    action: str
    rule: str
    reason: str
    input_text: str | None
    source_id: int | None
    new_claim_id: int | None
    affected_claim_ids: list[int]
    confidence_before: dict[str, float]
    confidence_after: dict[str, float]
    recorded_at: datetime


class SegmentOut(BaseModel):
    """The part of the input a result came from: segment `index` of `of` (1-based),
    characters [start, end) of the statement's text."""

    index: int
    of: int
    start: int
    end: int
    text: str


Outcome = Literal["accepted", "corroborated", "superseded", "rejected", "disputed",
                  "ended", "nothing_to_close", "ambiguous", "unparsed"]


class IngestResultOut(BaseModel):
    decision: DecisionOut
    claim_id: int | None
    follow_ups: list[DecisionOut]
    # accepted, corroborated, superseded (accepted, replacing an older value), rejected,
    # disputed (contested), ambiguous or unparsed (nothing stored; retryable).
    # A negated statement: ended (closed the claim it denies), nothing_to_close, or
    # rejected (not applied); none of them stores a claim.
    outcome: Outcome
    segment: SegmentOut | None = None
    extraction_method: str | None = None  # rule, llm, fallback; failed if nothing extracted


class IngestSummary(BaseModel):
    """How much of the input was understood. `partial` is true when some segments
    were understood and others were not. `extraction` says the same in one word:
    complete, partial or failed."""

    segments: int
    understood: int
    not_understood: int
    partial: bool
    extraction: Literal["complete", "partial", "failed"]
    outcomes: dict[str, int]
    retry_decision_ids: list[int]   # UNPARSED rows: POST /ingest/retry/{id}


class IngestResponse(BaseModel):
    results: list[IngestResultOut]
    summary: IngestSummary


class RetryRequest(BaseModel):
    """Every field is optional. By default a retry restores the original call's envelope:
    its scope, event time, message ref and time, and conditions. It is recorded now."""
    text: str | None = None              # edited text; default: the original segment
    event_time: datetime | None = None   # default: the original event time
    recorded_at: datetime | None = None  # default: now, when the system learns it
    context: dict[str, str] | None = None  # default: the original scope


# --- entities, sources, claims ----------------------------------------------

class EntityIn(BaseModel):
    name: str = Field(min_length=1)
    type: str | None = None
    aliases: list[str] = Field(default_factory=list)
    exists_from: datetime | None = None


class EntityOut(_Orm):
    id: int
    canonical_name: str
    type: str
    aliases: list[str]
    exists_from: datetime | None


class SourceOut(_Orm):
    id: int
    name: str
    kind: str
    reliability: float


class ClaimOut(BaseModel):
    id: int
    subject_entity_id: int
    subject: str
    predicate: str
    value: str
    object_type: str
    raw_text: str
    context: dict[str, str]
    valid_from: datetime
    valid_to: datetime | None
    recorded_at: datetime
    retracted_at: datetime | None
    status: str
    is_stale: bool
    stale_reason: str | None
    rejection_reason: str | None
    confidence: float
    source: SourceOut
    supersedes_id: int | None
    superseded_by_id: int | None
    refines_id: int | None


class EvidenceOut(BaseModel):
    source: SourceOut
    raw_text: str
    extraction_confidence: float
    event_time: datetime
    recorded_at: datetime
    source_ref: str | None = None  # the message it came from, if the caller gave one


class RevisionOut(_Orm):
    valid_from: datetime
    valid_to: datetime | None
    status: str
    confidence: float
    is_stale: bool
    stale_reason: str | None
    recorded_at: datetime
    decision_id: int | None


class EdgeOut(_Orm):
    type: str
    src_kind: str
    src_id: int
    dst_kind: str
    dst_id: int


class DependencyOut(BaseModel):
    on_entity: str
    on_predicate: str
    operator: str
    value: str


class ConflictOut(BaseModel):
    id: int
    status: str
    claim_a: ClaimOut
    claim_b: ClaimOut
    prior_status_a: str
    resolution: str | None
    note: str | None
    detected_at: datetime
    resolved_at: datetime | None


class ClaimDetail(BaseModel):
    claim: ClaimOut
    evidence: list[EvidenceOut]
    decisions: list[DecisionOut]
    revisions: list[RevisionOut]
    edges: list[EdgeOut]
    dependencies: list[DependencyOut]
    dependents: list[int]   # claims that (transitively) rest on this one
    lineage: list[int]      # supersession chain this claim belongs to, oldest first


class ResolveRequest(BaseModel):
    resolution: Literal["keep_a", "keep_b", "keep_both"]
    note: str | None = None


class ResolveResponse(BaseModel):
    decision: DecisionOut
    conflict: ConflictOut


# --- retrieval --------------------------------------------------------------

class AnswerEvidence(BaseModel):
    """One statement that supports an answer, as it was recorded."""

    source: str
    quote: str
    recorded_at: datetime
    hedged: bool
    extraction_method: str | None
    source_ref: str | None = None


class AnswerItem(BaseModel):
    claim_id: int
    subject: str
    predicate: str
    value: str
    status: str
    context: dict[str, str]
    valid_from: datetime
    valid_to: datetime | None
    confidence: float          # effective: stored confidence with time decay applied
    stored_confidence: float
    is_stale: bool
    stale_reason: str | None
    sources: list[SourceOut]
    score: float
    evidence: list[AnswerEvidence] = Field(default_factory=list)


class ConflictNote(BaseModel):
    conflict_id: int
    claim_id: int
    other_claim_id: int
    other_value: str
    other_sources: list[str]


class QueryAnswer(BaseModel):
    subject: str
    predicate: str | None
    context: dict[str, str]
    as_of_valid_time: datetime
    as_of_record_time: datetime | None
    found: bool
    answer: AnswerItem | None
    alternatives: list[AnswerItem]
    open_conflicts: list[ConflictNote]
    rejected_challenges: list[str]
    text: str
    # Why the top answer may be wrong (open conflict, stale, low confidence, only hedged
    # evidence). Empty when nothing known argues against it.
    uncertainty: list[str] = Field(default_factory=list)


class TimelineEntry(BaseModel):
    claim_id: int
    predicate: str
    value: str
    status: str
    context: dict[str, str]
    valid_from: datetime
    valid_to: datetime | None
    recorded_at: datetime
    retracted_at: datetime | None
    confidence: float
    is_stale: bool
    rejection_reason: str | None
    sources: list[str]


class TimelineResponse(BaseModel):
    entity: EntityOut
    timeline: list[TimelineEntry]


class ParsedQueryOut(BaseModel):
    question: str
    subject: str | None
    predicate: str | None
    context: dict[str, str]
    as_of_valid_time: datetime | None
    as_of_record_time: datetime | None
    mode: str


class QueryResponse(BaseModel):
    parsed: ParsedQueryOut | None = None
    # How the question was read: specific | profile | historical | context | search.
    question_type: str | None = None
    answers: list[QueryAnswer] = Field(default_factory=list)
    history: list[TimelineEntry] = Field(default_factory=list)
    # True when nothing in memory answers the question; abstain_reason says why.
    abstained: bool = False
    abstain_reason: str | None = None
