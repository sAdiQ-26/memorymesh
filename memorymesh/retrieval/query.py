"""Context-aware retrieval over the claim store.

Two time axes on every query:
- as_of_valid_time: the moment in the world being asked about (default: now)
- as_of_record_time: answer with only what the system had recorded by then
  (default: everything it knows today)

"What is true now?"                -> neither set
"What was true in March?"          -> valid time = March
"What did we believe on May 1?"    -> record time = May 1 (valid time defaults to it)
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from memorymesh.core.models import (
    BELIEVED, Claim, ClaimRevision, ClaimStatus, Conflict, Entity,
)
from memorymesh.core.predicates import REGISTRY, PredicateRegistry
from memorymesh.core.schemas import (
    AnswerItem, ConflictNote, ParsedQueryOut, QueryAnswer, QueryResponse, SourceOut,
    TimelineEntry,
)
from memorymesh.core.timeutil import Clock, contains, fmt, to_naive_utc
from memorymesh.engine import confidence as conf
from memorymesh.extraction.entities import EntityResolver
from memorymesh.retrieval import ranking
from memorymesh.retrieval.embeddings import Embedder, HashingEmbedder
from memorymesh.retrieval.nl_parser import parse_question


@dataclass
class ClaimState:
    """A claim as it stood at some record time."""

    claim: Claim
    valid_from: datetime
    valid_to: datetime | None
    status: str
    confidence: float
    is_stale: bool
    stale_reason: str | None


class QueryService:
    def __init__(
        self,
        session: Session,
        clock: Clock | None = None,
        registry: PredicateRegistry = REGISTRY,
        embedder: Embedder | None = None,
    ):
        self.session = session
        self.clock = clock or Clock()
        self.registry = registry
        self.embedder = embedder or HashingEmbedder()
        self.entities = EntityResolver(session, self.clock)

    # -- state reconstruction -------------------------------------------------

    def _states(self, claims: list[Claim], record_time: datetime | None) -> list[ClaimState]:
        """Current state of each claim, or its state as of `record_time`."""
        if record_time is None:
            return [ClaimState(c, c.valid_from, c.valid_to, c.status, c.confidence,
                               c.is_stale, c.stale_reason) for c in claims]
        states = []
        for claim in claims:
            if claim.recorded_at > record_time:
                continue  # not known yet
            revision = self.session.scalars(
                select(ClaimRevision).where(
                    ClaimRevision.claim_id == claim.id,
                    ClaimRevision.recorded_at <= record_time,
                ).order_by(ClaimRevision.recorded_at.desc(), ClaimRevision.id.desc())
            ).first()
            if revision is None:
                continue
            states.append(ClaimState(
                claim, revision.valid_from, revision.valid_to, revision.status,
                revision.confidence, revision.is_stale, revision.stale_reason))
        return states

    def _sources(self, claim: Claim, record_time: datetime | None) -> list[SourceOut]:
        seen: dict[int, SourceOut] = {}
        for evidence in claim.evidence:
            if record_time is None or evidence.recorded_at <= record_time:
                seen.setdefault(evidence.source_id, SourceOut.model_validate(evidence.source))
        return list(seen.values())

    def _item(self, state: ClaimState, effective: float, score: float,
              record_time: datetime | None) -> AnswerItem:
        claim = state.claim
        return AnswerItem(
            claim_id=claim.id, subject=claim.subject.canonical_name, predicate=claim.predicate,
            value=claim.object_value, status=state.status, context=claim.context or {},
            valid_from=state.valid_from, valid_to=state.valid_to,
            confidence=round(effective, 4), stored_confidence=round(state.confidence, 4),
            is_stale=state.is_stale, stale_reason=state.stale_reason,
            sources=self._sources(claim, record_time), score=round(score, 4),
        )

    # -- structured queries -----------------------------------------------------

    def get(
        self,
        subject: str,
        predicate: str,
        context: dict | None = None,
        as_of_valid_time: datetime | date | str | None = None,
        as_of_record_time: datetime | date | str | None = None,
    ) -> QueryAnswer:
        """Best answer for one subject and predicate at the given times."""
        record_time = to_naive_utc(as_of_record_time)
        valid_time = to_naive_utc(as_of_valid_time) or record_time or self.clock.now()
        scope = {str(k).lower(): str(v).lower() for k, v in (context or {}).items()}
        predicate = self.registry.canonical(predicate)
        spec = self.registry.get(predicate)
        entity = self.entities.find(subject)

        def answer(found, top, others, conflicts, challenges, text):
            return QueryAnswer(
                subject=entity.canonical_name if entity else subject, predicate=predicate,
                context=scope, as_of_valid_time=valid_time, as_of_record_time=record_time,
                found=found, answer=top, alternatives=others, open_conflicts=conflicts,
                rejected_challenges=challenges, text=text)

        if entity is None:
            return answer(False, None, [], [], [], f"No memory of '{subject}'.")

        claims = list(self.session.scalars(
            select(Claim).where(Claim.subject_entity_id == entity.id,
                                Claim.predicate == predicate).order_by(Claim.id)))
        states = self._states(claims, record_time)

        ranked: list[tuple[float, ClaimState, float]] = []
        for state in states:
            if state.status not in BELIEVED:
                continue
            if not contains(state.valid_from, state.valid_to, valid_time):
                continue
            match = ranking.context_match(scope, state.claim.context)
            if match == 0.0:
                continue
            effective = conf.effective_confidence(
                state.confidence, spec, state.valid_to,
                conf.last_confirmed(state.claim, record_time), valid_time)
            total = ranking.score(1.0, effective, match,
                                  ranking.recency(state.valid_from, valid_time))
            ranked.append((total, state, effective))

        # A claim that has been refined gives way to its refinement when both apply.
        present = {state.claim.id for _, state, _ in ranked}
        refined_away = {state.claim.refines_id for _, state, _ in ranked
                        if state.claim.refines_id in present}
        ranked = [r for r in ranked if r[1].claim.id not in refined_away]
        # Ties go to the claim that was recorded first (the incumbent).
        ranked.sort(key=lambda r: (-r[0], r[1].claim.id))

        items = [self._item(state, effective, total, record_time)
                 for total, state, effective in ranked]
        if not items:
            when = f" as of {fmt(valid_time)}" if as_of_valid_time or record_time else ""
            where = f" in scope {scope}" if scope else ""
            return answer(False, None, [], [], [],
                          f"No memory of {entity.canonical_name} {predicate}{where}{when}.")

        conflicts = self._open_conflicts([i.claim_id for i in items], record_time)
        challenges = self._rejected_challenges(states, scope, valid_time)
        text = self._text(items, conflicts, challenges, spec.single_valued)
        return answer(True, items[0], items[1:], conflicts, challenges, text)

    def profile(
        self,
        subject: str,
        context: dict | None = None,
        as_of_valid_time: datetime | date | str | None = None,
        as_of_record_time: datetime | date | str | None = None,
    ) -> list[QueryAnswer]:
        """One answer per predicate known for a subject."""
        entity = self.entities.find(subject)
        if entity is None:
            return []
        predicates = self.session.scalars(
            select(Claim.predicate).where(Claim.subject_entity_id == entity.id)
            .distinct().order_by(Claim.predicate)).all()
        answers = [self.get(subject, p, context, as_of_valid_time, as_of_record_time)
                   for p in predicates]
        return [a for a in answers if a.found]

    def history(self, subject: str, predicate: str | None = None,
                context: dict | None = None) -> list[TimelineEntry]:
        """Every claim ever recorded for a subject (and predicate), oldest validity first.

        Includes superseded, rejected and retracted claims: this is the full record.
        """
        entity = self.entities.find(subject)
        if entity is None:
            return []
        query = select(Claim).where(Claim.subject_entity_id == entity.id)
        if predicate:
            query = query.where(Claim.predicate == self.registry.canonical(predicate))
        entries = []
        for claim in self.session.scalars(query.order_by(Claim.predicate, Claim.valid_from,
                                                         Claim.id)):
            if context and ranking.context_match(context, claim.context) == 0.0:
                continue
            entries.append(TimelineEntry(
                claim_id=claim.id, predicate=claim.predicate, value=claim.object_value,
                status=claim.status, context=claim.context or {}, valid_from=claim.valid_from,
                valid_to=claim.valid_to, recorded_at=claim.recorded_at,
                retracted_at=claim.retracted_at, confidence=round(claim.confidence, 4),
                is_stale=claim.is_stale, rejection_reason=claim.rejection_reason,
                sources=[s.name for s in self._sources(claim, None)],
            ))
        return entries

    # -- natural-language queries -----------------------------------------------

    def ask(self, question: str) -> QueryResponse:
        """Answer a natural-language question by parsing it into a structured query."""
        names = {e.canonical_name: list(e.aliases or [])
                 for e in self.session.scalars(select(Entity))}
        parsed = parse_question(question, names, self.clock.now(), self.registry)
        response = QueryResponse(parsed=ParsedQueryOut(
            question=question, subject=parsed.subject, predicate=parsed.predicate,
            context=parsed.context, as_of_valid_time=parsed.as_of_valid_time,
            as_of_record_time=parsed.as_of_record_time, mode=parsed.mode))
        if parsed.subject is None:
            response.answers = self.search(question)
        elif parsed.mode == "history":
            response.history = self.history(parsed.subject, parsed.predicate, parsed.context)
        elif parsed.predicate is None:
            response.answers = self.profile(parsed.subject, parsed.context,
                                            parsed.as_of_valid_time, parsed.as_of_record_time)
        else:
            response.answers = [self.get(parsed.subject, parsed.predicate, parsed.context,
                                         parsed.as_of_valid_time, parsed.as_of_record_time)]
        return response

    def search(self, text: str, limit: int = 3) -> list[QueryAnswer]:
        """Fallback when no known entity is named: rank current claims by text similarity."""
        now = self.clock.now()
        candidates = [c for c in self.session.scalars(
            select(Claim).where(Claim.status.in_(BELIEVED)))
            if contains(c.valid_from, c.valid_to, now)]
        if not candidates:
            return []
        documents = [f"{c.subject.canonical_name} {c.predicate.replace('_', ' ')} "
                     f"{c.object_value} {c.raw_text}" for c in candidates]
        vectors = self.embedder.embed([text] + documents)
        scored = []
        for claim, vector in zip(candidates, vectors[1:]):
            relevance = max(0.0, sum(a * b for a, b in zip(vectors[0], vector)))
            effective = conf.claim_effective_confidence(claim, self.registry, now)
            total = ranking.score(relevance, effective, 1.0,
                                  ranking.recency(claim.valid_from, now))
            scored.append((total, claim))
        scored.sort(key=lambda pair: (-pair[0], pair[1].id))
        answers, seen = [], set()
        for total, claim in scored:
            slot = (claim.subject_entity_id, claim.predicate, claim.context_key)
            if total <= 0 or slot in seen:
                continue
            seen.add(slot)
            answers.append(self.get(claim.subject.canonical_name, claim.predicate,
                                    claim.context))
            if len(answers) >= limit:
                break
        return answers

    # -- supporting detail ------------------------------------------------------

    def _open_conflicts(self, claim_ids: list[int],
                        record_time: datetime | None) -> list[ConflictNote]:
        if not claim_ids:
            return []
        conflicts = self.session.scalars(select(Conflict).where(
            or_(Conflict.claim_a_id.in_(claim_ids), Conflict.claim_b_id.in_(claim_ids))
        ).order_by(Conflict.id)).all()
        notes = []
        for conflict in conflicts:
            if record_time is None:
                is_open = conflict.resolved_at is None
            else:
                is_open = conflict.detected_at <= record_time and (
                    conflict.resolved_at is None or conflict.resolved_at > record_time)
            if not is_open:
                continue
            # `claim_ids` is in rank order: report the conflict from the side of the
            # better-ranked claim, so the top answer always carries its own conflicts.
            sides = [conflict.claim_a_id, conflict.claim_b_id]
            mine = min(sides, key=lambda cid: claim_ids.index(cid) if cid in claim_ids
                       else len(claim_ids))
            other_id = sides[1] if mine == sides[0] else sides[0]
            other = self.session.get(Claim, other_id)
            notes.append(ConflictNote(
                conflict_id=conflict.id, claim_id=mine, other_claim_id=other.id,
                other_value=other.object_value,
                other_sources=[s.name for s in self._sources(other, record_time)]))
        return notes

    def _rejected_challenges(self, states: list[ClaimState], scope: dict,
                             valid_time: datetime) -> list[str]:
        """Rejected claims about this slot that were dated at or before the time asked about."""
        return [
            f"'{s.claim.object_value}' from source '{s.claim.source.name}'"
            for s in states
            if s.status == ClaimStatus.REJECTED.value
            and s.valid_from <= valid_time
            and ranking.context_match(scope, s.claim.context) > 0.0
        ]

    @staticmethod
    def _text(items: list[AnswerItem], conflicts: list[ConflictNote], challenges: list[str],
              single_valued: bool) -> str:
        top = items[0]
        scope = f", scope {top.context}" if top.context else ""
        window = f"valid {fmt(top.valid_from)} to {fmt(top.valid_to)}"
        if single_valued:
            value = top.value
            detail = f"confidence {top.confidence:.2f}, {top.status}, {window}{scope}"
        else:
            value = ", ".join(i.value for i in items)
            detail = f"{len(items)} value(s), top confidence {top.confidence:.2f}"
        parts = [f"Answer: {value} ({detail})."]

        mine = [c for c in conflicts if c.claim_id == top.claim_id]
        if mine:
            others = "; ".join(
                f"'{c.other_value}' from source '{', '.join(c.other_sources)}'" for c in mine)
            parts.append(f"Note: {len(mine)} unresolved conflict(s): {others}.")
        if single_valued:
            contested_ids = {c.other_claim_id for c in conflicts}
            elsewhere = [i for i in items[1:] if i.claim_id not in contested_ids]
            if elsewhere:
                parts.append("Also applies: " + "; ".join(
                    f"{i.value} ({i.context or 'general, no scope'})" for i in elsewhere) + ".")
        if challenges:
            parts.append(f"Rejected: {len(challenges)} conflicting claim(s) were not "
                         f"believed ({'; '.join(challenges)}).")
        if top.is_stale:
            parts.append(f"Warning: flagged stale. {top.stale_reason}.")
        return " ".join(parts)
