"""Context-aware retrieval over the claim store.

Two time axes on every query:
- as_of_valid_time: the moment in the world being asked about (default: now)
- as_of_record_time: answer with only what the system had recorded by then
  (default: everything it knows today)

"What is true now?"                -> neither set
"What was true in March?"          -> valid time = March
"What did we believe on May 1?"    -> record time = May 1 (valid time defaults to it)

`ask()` keeps every constraint it parsed (subject, predicate, scope, date) on every
path, and abstains when nothing in memory answers: an unknown subject or predicate, no
claim at the time asked about, or, for a search by words, nothing whose relevance
reaches the floor (ranking.RELEVANCE_FLOOR, tuned on eval/questions_dev.yaml).

Relevance is word coverage: for each content word of the question, the best cosine
similarity to any word of the claim (subject, predicate and its keywords, value, scope),
averaged over the question's words. 1.0 means every asked word is found in the claim.
Comparing word to word, not the question to a whole claim, keeps a one-word question
from being diluted by a long claim description. To bound the cost, word vectors are
cached per embedder, each word pair is compared once per search, and at most
ranking.SEARCH_CANDIDATES claims (a cheap trigram shortlist) are scored (Decision 60).
"""


from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from memorymesh.core.models import (
    BELIEVED, Claim, ClaimRevision, ClaimStatus, Conflict, Entity,
)
from memorymesh.core.predicates import REGISTRY, PredicateRegistry
from memorymesh.core.schemas import (
    AnswerEvidence, AnswerItem, ConflictNote, ParsedQueryOut, QueryAnswer, QueryResponse,
    SourceOut, TimelineEntry,
)
from memorymesh.core.timeutil import Clock, contains, fmt, to_naive_utc
from memorymesh.engine import confidence as conf
from memorymesh.engine.dependencies import DependencyManager
from memorymesh.engine.rules import ESTABLISHED_CONFIDENCE
from memorymesh.extraction.entities import EntityResolver
from memorymesh.retrieval import ranking
from memorymesh.retrieval.embeddings import Embedder, HashingEmbedder, cosine, word_vectors
from memorymesh.retrieval.nl_parser import ParsedQuery, content_words, parse_question

WORD_RE = re.compile(r"[^\W_]+")
# Stateless, so one is shared and its word-vector cache outlives each QueryService.
DEFAULT_EMBEDDER = HashingEmbedder()


def question_type(parsed: ParsedQuery) -> str:
    """How a question was read: historical, context, specific, profile or search."""
    if parsed.mode == "history" or parsed.as_of_valid_time or parsed.as_of_record_time:
        return "historical"
    if parsed.context:
        return "context"
    if parsed.predicate:
        return "specific"
    if parsed.subject and not parsed.content_words:
        return "profile"
    return "search"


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
        relevance_floor: float = ranking.RELEVANCE_FLOOR,
        search_candidates: int = ranking.SEARCH_CANDIDATES,
    ):
        self.session = session
        self.clock = clock or Clock()
        self.registry = registry
        self.embedder = embedder or DEFAULT_EMBEDDER
        self.relevance_floor = relevance_floor
        self.search_candidates = search_candidates
        self.entities = EntityResolver(session, self.clock)
        self.dependencies = DependencyManager(session, registry)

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
            # The last revision written (insert order), among those recorded by then. Not
            # the latest supplied record time: a backdated write appends a revision with
            # an earlier recorded_at than revisions written before it (Decision 61).
            revision = self.session.scalars(
                select(ClaimRevision).where(
                    ClaimRevision.claim_id == claim.id,
                    ClaimRevision.recorded_at <= record_time,
                ).order_by(ClaimRevision.id.desc())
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
            evidence=[AnswerEvidence(source=e.source.name, quote=e.raw_text,
                                     recorded_at=e.recorded_at, hedged=bool(e.hedged),
                                     extraction_method=e.extraction_method,
                                     source_ref=e.source_ref)
                      for e in claim.evidence
                      if record_time is None or e.recorded_at <= record_time],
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

        def answer(found, top, others, conflicts, challenges, text, uncertainty=()):
            return QueryAnswer(
                subject=entity.canonical_name if entity else subject, predicate=predicate,
                context=scope, as_of_valid_time=valid_time, as_of_record_time=record_time,
                found=found, answer=top, alternatives=others, open_conflicts=conflicts,
                rejected_challenges=challenges, text=text, uncertainty=list(uncertainty))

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
            if as_of_valid_time is not None and record_time is None:
                # Asked about a given time: conditions are checked at that time, not now,
                # so a later change does not flag an earlier answer (Decision 52).
                state.stale_reason = self.dependencies.problems_at(state.claim, valid_time)
                state.is_stale = state.stale_reason is not None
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
        return answer(True, items[0], items[1:], conflicts, challenges, text,
                      self._uncertainty(items[0], conflicts))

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
                context: dict | None = None,
                during: tuple[datetime, datetime] | None = None) -> list[TimelineEntry]:
        """Every claim ever recorded for a subject (and predicate), oldest validity first.

        Includes superseded, rejected and retracted claims: this is the full record.
        With `during` = [start, end), only claims whose validity window overlaps that
        period are listed ("history of X in 2024", audit fix 2).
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
            if during and not (claim.valid_from < during[1]
                               and (claim.valid_to is None or claim.valid_to > during[0])):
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
        """Answer a natural-language question, keeping every constraint it states.

        - subject and predicate: that one fact, at the time and scope asked about;
        - predicate only: that fact for every subject that has it;
        - subject only, nothing else asked: the subject's profile;
        - otherwise: a search by the question's content words, limited to the subject
          (if named), scope and time, that keeps only claims above the relevance floor.
        When nothing is found the response abstains and says why.
        """
        names = {e.canonical_name: list(e.aliases or [])
                 for e in self.session.scalars(select(Entity))}
        parsed = parse_question(question, names, self.clock.now(), self.registry)
        response = QueryResponse(question_type=question_type(parsed), parsed=ParsedQueryOut(
            question=question, subject=parsed.subject, predicate=parsed.predicate,
            context=parsed.context, as_of_valid_time=parsed.as_of_valid_time,
            as_of_record_time=parsed.as_of_record_time, mode=parsed.mode))
        times = (parsed.as_of_valid_time, parsed.as_of_record_time)
        reason = None
        if parsed.unknown_subject and not self._known_name(parsed.unknown_subject):
            # A named subject that is not in memory is not a question about everyone
            # (audit fix 1). Only a question with no subject searches all subjects.
            response.abstained = True
            response.abstain_reason = f"I have no memory about {parsed.unknown_subject}."
            return response
        if parsed.mode == "history":
            if parsed.subject:
                response.history = self.history(parsed.subject, parsed.predicate,
                                                parsed.context, parsed.valid_period)
                period = (f" between {fmt(parsed.valid_period[0])} and "
                          f"{fmt(parsed.valid_period[1])}" if parsed.valid_period else "")
                reason = (f"No recorded history of {parsed.subject} "
                          f"{parsed.predicate or ''}".rstrip() + period + ".")
            else:
                reason = "A history question needs a subject that is in memory."
        elif parsed.predicate and parsed.subject:
            response.answers = [self.get(parsed.subject, parsed.predicate, parsed.context,
                                         *times)]
        elif parsed.predicate:
            response.answers = self._for_every_subject(parsed.predicate, parsed.context, *times)
            reason = f"No memory of '{parsed.predicate}' for anyone" + self._where_when(
                parsed.context, *times) + "."
        elif parsed.subject and not parsed.content_words:
            response.answers = self.profile(parsed.subject, parsed.context, *times)
            reason = f"No memory of {parsed.subject}{self._where_when(parsed.context, *times)}."
        else:
            response.answers, reason = self._search(
                parsed.content_words, parsed.subject, parsed.context, *times)
        if not any(a.found for a in response.answers) and not response.history:
            response.abstained = True
            unanswered = [a.text for a in response.answers if not a.found]
            response.abstain_reason = unanswered[0] if unanswered else reason
        return response

    def _known_name(self, name: str) -> bool:
        """True if `name` is an entity, or a value some claim stores ("Delhi"), so a
        question naming it is not about an unknown subject."""
        if name == "you":
            return False
        if self.entities.find(name) is not None:
            return True
        return self.session.scalar(select(Claim.id).where(
            func.lower(Claim.object_value) == name.casefold()).limit(1)) is not None

    def search(self, text: str, limit: int = 3) -> list[QueryAnswer]:
        """Current claims relevant to `text`; empty when nothing reaches the floor."""
        return self._search(content_words(text, [], []), limit=limit)[0]

    def _for_every_subject(self, predicate: str, context: dict, as_of_valid_time,
                           as_of_record_time) -> list[QueryAnswer]:
        """One answer per subject that has a claim for `predicate` at that time and scope."""
        predicate = self.registry.canonical(predicate)
        subjects = self.session.scalars(
            select(Entity).join(Claim, Claim.subject_entity_id == Entity.id)
            .where(Claim.predicate == predicate).distinct().order_by(Entity.id)).all()
        answers = [self.get(e.canonical_name, predicate, context, as_of_valid_time,
                            as_of_record_time) for e in subjects]
        found = [a for a in answers if a.found]
        found.sort(key=lambda a: -a.answer.score)
        return found

    @staticmethod
    def _where_when(context: dict, valid_time, record_time) -> str:
        where = f" in scope {context}" if context else ""
        when = f" as of {fmt(valid_time)}" if valid_time else ""
        known = f" as known on {fmt(record_time)}" if record_time else ""
        return where + when + known

    def _document(self, claim: Claim) -> str:
        """The words a claim is searched by: subject, predicate and its keywords, value."""
        keywords = " ".join(self.registry.get(claim.predicate).keywords)
        scope = " ".join(str(v) for v in (claim.context or {}).values())
        return (f"{claim.subject.canonical_name} {claim.predicate.replace('_', ' ')} "
                f"{keywords} {claim.object_value} {scope}")

    def _relevance(self, words: list[str], candidates: list[Claim],
                   priors: list[float] | None = None) -> list[float]:
        """Word coverage of `words` by each candidate claim (see the module docstring).

        Only the shortlisted claims are scored; the others get 0, below any floor.
        `priors` break ties in the shortlist.
        """
        documents = [frozenset(WORD_RE.findall(self._document(c).casefold()))
                     for c in candidates]
        scored = ranking.shortlist(words, documents, self.search_candidates, priors)
        vocabulary = sorted({w for i in scored for w in documents[i]})
        vectors = word_vectors(self.embedder, words + vocabulary)
        pairs: dict[tuple[str, str], float] = {}

        def similarity(question_word: str, word: str) -> float:
            if (question_word, word) not in pairs:
                pairs[question_word, word] = cosine(vectors[question_word], vectors[word])
            return pairs[question_word, word]

        relevances = [0.0] * len(candidates)
        for i in scored:
            relevances[i] = sum(max((similarity(q, d) for d in documents[i]), default=0.0)
                                for q in words) / len(words)
        return relevances

    def _search(self, words: list[str], subject: str | None = None,
                context: dict | None = None, as_of_valid_time=None, as_of_record_time=None,
                limit: int = 3) -> tuple[list[QueryAnswer], str | None]:
        """Rank the claims that hold at the time asked about by relevance to `words`.

        Only claims of `subject` (if given) and in `context` take part. A claim whose
        relevance is under the floor is never returned. Returns the answers and, when
        there are none, the reason.
        """
        record_time = to_naive_utc(as_of_record_time)
        valid_time = to_naive_utc(as_of_valid_time) or record_time or self.clock.now()
        about = f" about {subject}" if subject else ""
        text = " ".join(words)
        if not words:
            return [], "The question names nothing to look for."
        query = select(Claim).where(Claim.status.in_(BELIEVED))
        if subject:
            entity = self.entities.find(subject)
            if entity is None:
                return [], f"No memory of '{subject}'."
            query = query.where(Claim.subject_entity_id == entity.id)
        candidates = [c for c in self.session.scalars(query.order_by(Claim.id))
                      if contains(c.valid_from, c.valid_to, valid_time)
                      and ranking.context_match(context, c.context) > 0.0]
        if not candidates:
            return [], f"No memory{about}{self._where_when(context or {}, as_of_valid_time, None)}."
        # The final ranking's terms that need no extra query, for shortlist ties.
        priors = [c.confidence * ranking.context_match(context, c.context)
                  * ranking.recency(c.valid_from, valid_time) for c in candidates]
        try:
            relevances = self._relevance(words, candidates, priors)
        except Exception as error:  # the embedder may be a remote service; never a 500
            return [], (f"Search is unavailable ({type(error).__name__}), so no answer "
                        "was given.")
        scored, best = [], 0.0
        for claim, relevance in zip(candidates, relevances):
            best = max(best, relevance)
            if relevance < self.relevance_floor:
                continue
            effective = conf.claim_effective_confidence(claim, self.registry, valid_time)
            total = ranking.score(relevance, effective,
                                  ranking.context_match(context, claim.context),
                                  ranking.recency(claim.valid_from, valid_time))
            scored.append((total, claim))
        if not scored:
            return [], (f"Nothing in memory{about} is relevant to '{text}' (best relevance "
                        f"{best:.2f}, below the floor of {self.relevance_floor:.2f}).")
        scored.sort(key=lambda pair: (-pair[0], pair[1].id))
        answers, seen = [], set()
        for _, claim in scored:
            slot = (claim.subject_entity_id, claim.predicate, claim.context_key)
            if slot in seen:
                continue
            seen.add(slot)
            found = self.get(claim.subject.canonical_name, claim.predicate,
                             {**(claim.context or {}), **(context or {})},
                             as_of_valid_time, as_of_record_time)
            if found.found:
                answers.append(found)
            if len(answers) >= limit:
                break
        return answers, None if answers else f"No memory{about} holds at that time."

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
    def _uncertainty(top: AnswerItem, conflicts: list[ConflictNote]) -> list[str]:
        """What argues against the top answer, in words. Empty when nothing does."""
        reasons = [f"unresolved conflict with '{c.other_value}' from "
                   f"{', '.join(c.other_sources)}" for c in conflicts
                   if c.claim_id == top.claim_id]
        if top.is_stale:
            reasons.append(f"flagged stale: {top.stale_reason}")
        if top.confidence < ESTABLISHED_CONFIDENCE:
            reasons.append(f"confidence {top.confidence:.2f} is below "
                           f"{ESTABLISHED_CONFIDENCE:.2f}, the level the engine treats as "
                           "established")
        if top.evidence and all(e.hedged for e in top.evidence):
            reasons.append("every supporting statement was hedged ('maybe', 'I think')")
        return reasons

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
