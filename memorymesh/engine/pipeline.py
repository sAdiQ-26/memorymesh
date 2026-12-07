"""Ingestion pipeline: statement -> claims -> decision -> persisted state.

Steps for each statement:
1. EXTRACT candidate claims (Extractor).
2. NORMALISE entity, predicate, value, context and validity window.
3. MATCH existing believed claims for the same subject and predicate.
4. DECIDE with the ConflictEngine (pure rules, no database access).
5. APPLY the decision: write claims, evidence, edges, conflicts, revisions and
   one decision_log row.
6. PROPAGATE to dependent claims.

Invariants kept here:
- claims are never deleted;
- every change to a claim writes a decision_log row and a claim_revisions row;
- no part of a statement is silently dropped: rejected claims are stored, and each
  sentence that yields no claim is logged as UNPARSED with its text, so it can be
  audited and retried;
- a negated statement ("no longer uses Python 3.9") is never stored as a claim. It
  can only close the claim it denies (Action.END), and is logged either way.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import date, datetime

from sqlalchemy import inspect as sa_inspect
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from memorymesh.core.models import (
    DEFAULT_RELIABILITY, Action, Claim, ClaimEvidence, ClaimStatus, Conflict, ConflictStatus,
    DecisionLog, Edge, EdgeType, Source, SourceKind, context_key,
)
from memorymesh.core.predicates import (
    REGISTRY, PredicateRegistry, PredicateSpec, ValueRelation, normalize_operator,
    normalize_value, value_relation,
)
from memorymesh.core.timeutil import Clock, contains, to_naive_utc
from memorymesh.engine import confidence as conf
from memorymesh.engine.conflict import ConflictEngine
from memorymesh.engine.dependencies import DependencyManager
from memorymesh.engine.rules import (
    END_RULE, NOT_APPLIED_RULE, NOTHING_TO_CLOSE_RULE, resolve_dominant_evidence,
)
from memorymesh.engine.store import add_edge, believed_claims, snapshot
from memorymesh.engine.temporal import InsertionPlan
from memorymesh.engine.types import Candidate, Decision, RuleContext
from memorymesh.extraction.base import (
    AMBIGUOUS, ConflictJudge, DependencyCondition, ExtractedClaim, Extractor, Segment,
    extract_segments,
)
from memorymesh.extraction.entities import EntityResolver
from memorymesh.extraction.rule_based import RuleBasedExtractor

RESOLUTIONS = ("keep_a", "keep_b", "keep_both")
AUTO_RESOLUTION_RULE = "resolve_dominant_evidence"
# A conflict closed because a resolution elsewhere retracted one of its two claims.
CASCADE_RULE = "close_conflict_of_retracted_claim"


@dataclass
class SourceInput:
    name: str
    kind: str = SourceKind.USER_STATEMENT.value
    reliability: float | None = None  # default: by kind, see DEFAULT_RELIABILITY
    ref: str | None = None
    timestamp: datetime | date | str | None = None


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


def copy_evidence(evidence: ClaimEvidence, claim_id: int) -> ClaimEvidence:
    """The same piece of evidence for another claim, with every field: source, quote,
    times, message ref, extraction method, hedged flag and span (audit fix 4). Used for a
    resumed continuation and for pooled support, so neither loses provenance."""
    fields = [a.key for a in sa_inspect(ClaimEvidence).column_attrs
              if a.key not in ("id", "claim_id")]
    return ClaimEvidence(claim_id=claim_id, **{f: getattr(evidence, f) for f in fields})


UNPARSED_RULE = "no_claim_extracted"
AMBIGUOUS_RULE = "ambiguous_subject"

# What happened to one claim or segment, in the words the API and the UI use.
# "superseded" means: accepted, and it replaced an older value.
OUTCOMES = {
    Action.ADD.value: "accepted", Action.REFINE.value: "accepted",
    Action.COEXIST.value: "accepted", Action.CORROBORATE.value: "corroborated",
    Action.SUPERSEDE.value: "superseded", Action.RETROACTIVE_INSERT.value: "superseded",
    Action.REJECT.value: "rejected", Action.CONTRADICT.value: "disputed",
}
# A negated statement: it closed a claim, found nothing to close, or was not applied.
END_OUTCOMES = {END_RULE: "ended", NOTHING_TO_CLOSE_RULE: "nothing_to_close",
                NOT_APPLIED_RULE: "rejected"}


def outcome_of(decision: DecisionLog) -> str:
    """accepted, corroborated, superseded, rejected, disputed, ended, nothing_to_close,
    ambiguous or unparsed."""
    if decision.action == Action.UNPARSED.value:
        return "ambiguous" if decision.rule == AMBIGUOUS_RULE else "unparsed"
    if decision.action == Action.END.value:
        return END_OUTCOMES.get(decision.rule, "ended")
    return OUTCOMES.get(decision.action, decision.action.lower())


def all_hedged(claim: Claim) -> bool:
    """True when every statement supporting the claim was hedged ("maybe ...")."""
    return bool(claim.evidence) and all(bool(e.hedged) for e in claim.evidence)


@dataclass
class SegmentRef:
    """Where a result came from: segment `index` (1-based) of `of`, characters [start, end)."""

    index: int
    of: int
    start: int
    end: int
    text: str


@dataclass
class IngestResult:
    decision: DecisionLog
    claim: Claim | None                 # the claim created or corroborated, if any
    follow_ups: list[DecisionLog] = field(default_factory=list)  # staleness changes it caused
    segment: SegmentRef | None = None   # the part of the input it came from
    # How the claim was extracted: rule, llm or fallback; "failed" for a segment that
    # yielded no claim.
    method: str | None = None

    @property
    def outcome(self) -> str:
        return outcome_of(self.decision)


class IngestionPipeline:
    def __init__(
        self,
        session: Session,
        extractor: Extractor | None = None,
        judge: ConflictJudge | None = None,
        clock: Clock | None = None,
        registry: PredicateRegistry = REGISTRY,
        embedder=None,
        engine: ConflictEngine | None = None,
        auto_resolve: bool = False,
    ):
        """auto_resolve: opt in to the resolve_dominant_evidence policy (see rules.py)."""
        self.session = session
        self.auto_resolve = auto_resolve
        self.extractor = extractor or RuleBasedExtractor()
        self.judge = judge
        self.clock = clock or Clock()
        self.registry = registry
        self.embedder = embedder
        self.engine = engine or ConflictEngine()
        self.entities = EntityResolver(session, self.clock)
        self.dependencies = DependencyManager(session, registry)

    # -- sources ------------------------------------------------------------

    def get_or_create_source(self, source: SourceInput | str) -> Source:
        if isinstance(source, str):
            source = SourceInput(name=source)
        existing = self.session.scalars(select(Source).where(Source.name == source.name)).first()
        if existing is not None:
            return existing
        reliability = source.reliability
        if reliability is None:
            reliability = DEFAULT_RELIABILITY.get(source.kind, 0.5)
        created = Source(name=source.name, kind=source.kind, reliability=float(reliability),
                         ref=source.ref, timestamp=to_naive_utc(source.timestamp))
        self.session.add(created)
        self.session.flush()
        return created

    # -- ingestion ----------------------------------------------------------

    def ingest(
        self,
        text: str,
        source: SourceInput | str,
        *,
        event_time: datetime | date | str | None = None,
        valid_to: datetime | date | str | None = None,
        recorded_at: datetime | date | str | None = None,
        context: dict | None = None,
        depends_on: list[DependencyCondition] | None = None,
        commit: bool = True,
    ) -> list[IngestResult]:
        """Ingest one statement. Returns one result per extracted claim, and one per
        segment (sentence) that yielded no claim, in the order they appear.

        event_time: when the fact started to hold (valid time). Defaults to the
            timestamp of this message (`source.timestamp`), then to the record time.
        recorded_at: when the system learned it (record time). Defaults to now;
            settable for backfills and the demo.
        """
        recorded = to_naive_utc(recorded_at) or self.clock.now()
        # Changes dated after they were recorded take effect now, if their date has come.
        due = self.dependencies.recheck_all(recorded, recorded)
        src = self.get_or_create_source(source)
        # The time and ref of this message, not of the source's first one (item 5e).
        message = source if isinstance(source, SourceInput) else SourceInput(name=source)
        message_time = to_naive_utc(message.timestamp)
        event = to_naive_utc(event_time)
        segments = extract_segments(self.extractor, text, event or message_time or recorded)
        # What a retry of a failed segment needs to say the same thing again (audit fix 3).
        envelope = {
            "context": dict(context or {}), "event_time": _iso(event),
            "valid_to": _iso(to_naive_utc(valid_to)), "message_time": _iso(message_time),
            "source_ref": message.ref, "recorded_at": _iso(recorded),
            "depends_on": [asdict(d) for d in depends_on or []],
        }

        results: list[IngestResult] = []
        for index, segment in enumerate(segments, 1):
            ref = SegmentRef(index, len(segments), segment.start, segment.end, segment.text)
            if not segment.claims:
                log = self._log_unparsed(segment, ref, src, recorded, envelope)
                results.append(IngestResult(log, None, segment=ref, method="failed"))
            for item in segment.claims:
                result = self._ingest_claim(
                    item, src, event, to_naive_utc(valid_to), recorded, context or {},
                    depends_on or [], text, message_time, message.ref)
                result.segment = ref
                result.method = item.method
                results.append(result)
        if due and results:
            results[0].follow_ups[:0] = due
        if commit:
            self.session.commit()
        return results

    def _log_unparsed(self, segment: Segment, ref: SegmentRef, src: Source,
                      recorded: datetime, envelope: dict | None = None) -> DecisionLog:
        """Log a segment that yielded no claim. Its text and the envelope of the call are
        kept so it can be retried with the same scope, times and ref."""
        where = (f"segment {ref.index} of {ref.of} (characters {ref.start}-{ref.end})"
                 if ref.of > 1 else "this statement")
        log = DecisionLog(
            action=Action.UNPARSED.value,
            rule=AMBIGUOUS_RULE if segment.problem == AMBIGUOUS else UNPARSED_RULE,
            reason=(f"no claim could be extracted from {where}: {segment.detail}; nothing "
                    "was stored. The text is kept here and can be retried"),
            input_text=segment.text, source_id=src.id, affected_claim_ids=[],
            confidence_before={}, confidence_after={}, recorded_at=recorded,
            envelope=envelope,
        )
        self.session.add(log)
        self.session.flush()
        return log

    def retry_unparsed(self, decision_id: int, text: str | None = None,
                       event_time: datetime | date | str | None = None,
                       commit: bool = True, *,
                       recorded_at: datetime | date | str | None = None,
                       context: dict | None = None) -> list[IngestResult]:
        """Ingest the text of an UNPARSED segment again, as it was or edited.

        The original row is left as it was (the log is append-only); each new row says
        which row it retries. The source is the original one. The original call's
        envelope is restored (audit fix 3): scope, message time and ref, event time,
        valid_to and conditions, unless the caller overrides `event_time` or `context`.
        The record time is now, because that is when the system actually learns the
        claim; backdating it would make a record-time query show a claim the system had
        not understood yet. The original record time is kept in the envelope and named
        in the reason; pass `recorded_at` to override. A row logged before the envelope
        existed keeps the old defaults: start at the original record time.
        """
        original = self.session.get(DecisionLog, decision_id)
        if original is None:
            raise LookupError(f"decision {decision_id} not found")
        if original.action != Action.UNPARSED.value:
            raise ValueError(f"decision {decision_id} is {original.action}, "
                             "not an unparsed segment")
        source = self.session.get(Source, original.source_id)
        env = original.envelope
        text = text if text is not None else (original.input_text or "")
        if env is None:
            results = self.ingest(text, SourceInput(name=source.name, kind=source.kind),
                                  event_time=event_time or original.recorded_at,
                                  recorded_at=recorded_at,
                                  context=context, commit=False)
        else:
            results = self.ingest(
                text, SourceInput(name=source.name, kind=source.kind, ref=env["source_ref"],
                                  timestamp=env["message_time"]),
                # A statement with no date of its own held from when it was first said.
                event_time=(event_time or env["event_time"] or env["message_time"]
                            or env["recorded_at"]),
                valid_to=env["valid_to"],
                recorded_at=recorded_at,
                context=env["context"] if context is None else context,
                depends_on=[DependencyCondition(**d) for d in env["depends_on"]],
                commit=False)
        first = f" (first recorded {original.recorded_at:%Y-%m-%d})"
        for result in results:
            result.decision.reason += (f"; this is a retry of unparsed decision "
                                       f"#{original.id}{first}")
        if commit:
            self.session.commit()
        return results

    def recheck_dependencies(self, at: datetime | None = None,
                             commit: bool = True) -> list[DecisionLog]:
        """Re-check all dependencies at `at` (default: now). See DependencyManager.recheck_all."""
        at = to_naive_utc(at) or self.clock.now()
        logs = self.dependencies.recheck_all(at, at)
        if commit:
            self.session.commit()
        return logs

    def _ingest_claim(
        self, item: ExtractedClaim, src: Source, event: datetime | None,
        valid_to: datetime | None, recorded: datetime, context: dict,
        depends_on: list[DependencyCondition], text: str,
        message_time: datetime | None = None, message_ref: str | None = None,
    ) -> IngestResult:
        predicate = self.registry.canonical(item.predicate, self.embedder)
        spec = self.registry.get(predicate)
        entity = self.entities.resolve(item.subject, item.subject_type)
        merged = {**(item.context or {}), **context}
        scope = {str(k).strip().lower(): str(v).strip().lower() for k, v in merged.items()}
        key = context_key(scope)
        valid_from = item.valid_from or event or message_time or recorded

        candidate = Candidate(
            subject_id=entity.id, subject_name=entity.canonical_name, predicate=predicate,
            value=normalize_value(spec.value_type, item.object_value), context=scope,
            context_key=key, valid_from=valid_from, valid_to=item.valid_to or valid_to,
            strength=conf.evidence_strength(src.reliability, item.extraction_confidence),
            source_name=src.name, raw_text=item.raw_text or text,
            hedged=item.hedged, negated=item.negated, never=item.never,
            source_ref=message_ref,
        )
        if not item.negated:  # a negation never re-opens earlier rejected claims
            candidate.pooled_claim_ids, candidate.pooled_strength = self._pooled_support(
                candidate, spec, src)
        slot = believed_claims(self.session, entity.id, predicate, key)
        others = [
            c for c in believed_claims(self.session, entity.id, predicate)
            if c.context_key != key and contains(c.valid_from, c.valid_to, valid_from)
        ]
        decision = self.engine.decide(RuleContext(
            candidate=candidate, spec=spec, slot=slot, other_contexts=others,
            entity_exists_from=entity.exists_from,
            effective_confidence=lambda claim, at: conf.claim_effective_confidence(
                claim, self.registry, at),
            judge=self.judge, is_hedged=all_hedged,
        ))
        if decision.action == Action.END:
            return self._apply_end(decision, candidate, src, recorded)
        conditions = list(item.dependencies) + list(depends_on)
        result = self._apply(decision, candidate, item, src, spec, recorded, conditions)
        if self.auto_resolve and decision.action != Action.REJECT:
            result.follow_ups += self._auto_resolve(entity.id, predicate, recorded)
        return result

    def _pooled_support(self, cand: Candidate, spec: PredicateSpec,
                        src: Source) -> tuple[list[int], float | None]:
        """Earlier weak statements of the same value, pooled with this one (noisy-OR).

        A stored claim takes part if it has the same value and scope, its window
        contains the new start (any window for a timeless predicate), it has not
        been pooled into another claim yet, and it was either rejected by
        reject_low_credibility or retracted by the automatic resolution policy.
        A claim retracted by hand never takes part. Each source counts once.
        """
        losers = self.session.scalars(select(Claim).where(
            Claim.subject_entity_id == cand.subject_id, Claim.predicate == cand.predicate,
            Claim.context_key == cand.context_key,
            Claim.status.in_((ClaimStatus.REJECTED.value, ClaimStatus.RETRACTED.value)),
        ).order_by(Claim.id)).all()
        pool = [
            c for c in losers
            if value_relation(spec.value_type, cand.value, c.object_value) == ValueRelation.SAME
            and (not spec.time_varying or contains(c.valid_from, c.valid_to, cand.valid_from))
            and self._poolable(c)
        ]
        if not pool:
            return [], None
        best = {src.id: cand.strength}
        for claim in pool:
            for source_id, strength in conf.independent_strengths(claim.evidence).items():
                best[source_id] = max(best.get(source_id, 0.0), strength)
        return [c.id for c in pool], round(conf.noisy_or(list(best.values())), 6)

    def _poolable(self, claim: Claim) -> bool:
        already_pooled = self.session.scalars(select(Edge.id).where(
            Edge.type == EdgeType.DERIVED_FROM.value, Edge.dst_kind == "claim",
            Edge.dst_id == claim.id)).first()
        if already_pooled is not None:
            return False
        if claim.status == ClaimStatus.REJECTED.value:
            rule = self.session.scalars(select(DecisionLog.rule).where(
                DecisionLog.new_claim_id == claim.id)).first()
            return rule == "reject_low_credibility"
        resolutions = self.session.scalars(select(DecisionLog).where(
            DecisionLog.action == Action.RESOLVE.value).order_by(DecisionLog.id.desc())).all()
        last = next((log for log in resolutions if claim.id in (log.affected_claim_ids or [])),
                    None)
        return last is not None and last.rule == AUTO_RESOLUTION_RULE

    def _absorb_pooled(self, claim: Claim, pooled_ids: list[int], log: DecisionLog,
                       recorded: datetime) -> None:
        """Copy the evidence of pooled claims onto `claim`; the pooled claims stay unchanged."""
        for pooled_id in pooled_ids:
            pooled = self.session.get(Claim, pooled_id)
            for evidence in pooled.evidence:
                self.session.add(copy_evidence(evidence, claim.id))
                add_edge(self.session, EdgeType.SUPPORTS, "source", evidence.source_id,
                         "claim", claim.id, log, recorded)
            add_edge(self.session, EdgeType.DERIVED_FROM, "claim", claim.id, "claim", pooled_id,
                     log, recorded)
        self.session.flush()
        self.session.refresh(claim, ["evidence"])

    def _auto_resolve(self, subject_id: int, predicate: str, at: datetime) -> list[DecisionLog]:
        """Apply resolve_dominant_evidence to the open conflicts of one subject and predicate."""
        logs: list[DecisionLog] = []
        conflicts = self.session.scalars(select(Conflict).where(
            Conflict.status == ConflictStatus.OPEN.value).order_by(Conflict.id)).all()
        for conflict in conflicts:
            if conflict.status != ConflictStatus.OPEN.value:
                continue  # closed by an earlier resolution in this loop (a cascade)
            a = self.session.get(Claim, conflict.claim_a_id)
            b = self.session.get(Claim, conflict.claim_b_id)
            if (a.subject_entity_id, a.predicate) != (subject_id, predicate):
                continue
            retracted = ClaimStatus.RETRACTED.value
            support_a, support_b = conf.support(a), conf.support(b)
            if a.status == retracted or b.status == retracted:
                choice = "keep_b" if a.status == retracted else "keep_a"
                why = "the other side was already retracted"
            else:
                choice = resolve_dominant_evidence(support_a, support_b)
                why = (f"support {support_a:.2f} for #{a.id} against {support_b:.2f} for "
                       f"#{b.id}; a lead of at least the dominance margin")
            if choice is not None:
                logs.append(self.resolve_conflict(
                    conflict.id, choice, commit=False, rule=AUTO_RESOLUTION_RULE, at=at,
                    explanation=why))
        return logs

    # -- applying a decision --------------------------------------------------

    def _apply_end(self, decision: Decision, cand: Candidate, src: Source,
                   recorded: datetime) -> IngestResult:
        """A negated statement. Nothing new is stored; at most it closes claims.

        Only end_negated_claim changes anything: each target's window is closed at the
        statement's date (its status stays as it was, like any claim whose period ended).
        """
        targets = [self.session.get(Claim, i) for i in decision.target_ids]
        closes = decision.rule == END_RULE
        log = DecisionLog(
            action=decision.action.value, rule=decision.rule, reason=decision.reason,
            input_text=cand.raw_text, source_id=src.id,
            affected_claim_ids=list(decision.target_ids),
            confidence_before={str(t.id): t.confidence for t in targets},
            confidence_after={str(t.id): t.confidence for t in targets}, recorded_at=recorded,
        )
        self.session.add(log)
        self.session.flush()
        follow_ups: list[DecisionLog] = []
        if closes:
            for target in targets:
                target.valid_to = cand.valid_from
                snapshot(self.session, target, log, recorded)
            follow_ups = self.dependencies.reevaluate_slot(
                cand.subject_id, cand.predicate, recorded, recorded)
        self.session.flush()
        return IngestResult(log, targets[0] if closes else None, follow_ups)

    def _apply(
        self, decision: Decision, cand: Candidate, item: ExtractedClaim, src: Source,
        spec: PredicateSpec, recorded: datetime, conditions: list[DependencyCondition],
    ) -> IngestResult:
        targets = [self.session.get(Claim, i) for i in decision.target_ids]
        log = DecisionLog(
            action=decision.action.value, rule=decision.rule, reason=decision.reason,
            input_text=cand.raw_text, source_id=src.id,
            affected_claim_ids=list(decision.target_ids),
            confidence_before={str(t.id): t.confidence for t in targets},
            confidence_after={}, recorded_at=recorded,
        )
        self.session.add(log)
        self.session.flush()

        touched: dict[int, Claim] = {t.id: t for t in targets}
        action = decision.action

        if action == Action.CORROBORATE:
            claim = targets[0]
            self._add_evidence(claim, src, item, cand, recorded, log)
            if decision.extend_claim_id is not None and decision.plan is not None:
                for claim_id, clip_to in decision.plan.clip:
                    self._clip(self.session.get(Claim, claim_id), clip_to, claim, log, recorded)
                claim.valid_from = cand.valid_from
        else:
            claim = self._new_claim(cand, item, src, spec, recorded, log)
            touched[claim.id] = claim
            if action != Action.REJECT and cand.pooled_claim_ids:
                self._absorb_pooled(claim, cand.pooled_claim_ids, log, recorded)
                log.reason += (
                    f"; re-opened with the support of earlier claim(s) "
                    f"{', '.join(f'#{i}' for i in cand.pooled_claim_ids)} "
                    f"(not believed on their own; pooled strength {cand.pooled_strength:.2f}; "
                    "they stay as they were)")
            if action == Action.REJECT:
                claim.status = ClaimStatus.REJECTED.value
                claim.rejection_reason = decision.reason
                for target in targets:
                    add_edge(self.session, EdgeType.CONTRADICTS, "claim", claim.id,
                             "claim", target.id, log, recorded)
            elif action == Action.COEXIST:
                for target in targets:
                    add_edge(self.session, EdgeType.COEXISTS_WITH, "claim", claim.id,
                             "claim", target.id, log, recorded)
            elif action == Action.REFINE:
                self._apply_refine(claim, targets[0], log, recorded)
            elif action == Action.CONTRADICT:
                self._apply_contradict(claim, targets, log, recorded)
            elif action in (Action.SUPERSEDE, Action.RETROACTIVE_INSERT):
                for extra in self._apply_insertion(claim, decision.plan, log, recorded):
                    touched[extra.id] = extra
        if action != Action.REJECT:
            added = self._add_dependencies(claim, conditions, recorded)
            if action == Action.CORROBORATE and added:
                log.reason += (f"; the statement also states the condition(s) "
                               f"{', '.join(added)}, now kept on #{claim.id}")

        # Confidence depends on evidence and on open conflicts, so refresh both sides.
        for member in list(touched.values()):
            for opponent in conf.open_opponents(self.session, member):
                touched.setdefault(opponent.id, opponent)
        for member in touched.values():
            conf.recompute(self.session, member)

        log.new_claim_id = claim.id if action != Action.CORROBORATE else None
        log.affected_claim_ids = sorted(i for i in touched if i != log.new_claim_id)
        log.confidence_after = {str(i): c.confidence for i, c in sorted(touched.items())}
        for member in touched.values():
            snapshot(self.session, member, log, recorded)

        follow_ups: list[DecisionLog] = []
        if action != Action.REJECT:
            follow_ups += self.dependencies.evaluate_claim(claim, recorded, recorded)
            follow_ups += self.dependencies.reevaluate_slot(
                cand.subject_id, cand.predicate, recorded, recorded)
        self.session.flush()
        return IngestResult(log, claim, follow_ups)

    def _add_dependencies(self, claim: Claim, conditions: list[DependencyCondition],
                          recorded: datetime) -> list[str]:
        """Attach a statement's conditions to `claim`, new or corroborated, skipping any
        it already has. Returns the conditions added, as text."""
        have = {(d.on_entity_id, d.on_predicate, d.operator, d.value)
                for d in self.dependencies.dependencies_of(claim.id)}
        added = []
        for condition in conditions:
            on_entity = (self.entities.resolve(condition.entity) if condition.entity
                         else claim.subject)
            predicate = self.registry.canonical(condition.predicate)
            key = (on_entity.id, predicate, normalize_operator(condition.operator),
                   str(condition.value))
            if key in have:
                continue
            have.add(key)
            self.dependencies.add(claim, on_entity.id, predicate, condition.operator,
                                  condition.value, recorded)
            added.append(f"{on_entity.canonical_name} {predicate} {key[2]} {key[3]}")
        return added

    def _new_claim(self, cand: Candidate, item: ExtractedClaim, src: Source,
                   spec: PredicateSpec, recorded: datetime, log: DecisionLog) -> Claim:
        claim = Claim(
            subject_entity_id=cand.subject_id, predicate=cand.predicate,
            object_value=cand.value, object_type=spec.value_type.value, raw_text=cand.raw_text,
            context=cand.context, context_key=cand.context_key, valid_from=cand.valid_from,
            valid_to=cand.valid_to, recorded_at=recorded, status=ClaimStatus.ACTIVE.value,
            confidence=cand.strength, source_id=src.id,
        )
        self.session.add(claim)
        self.session.flush()
        add_edge(self.session, EdgeType.ABOUT, "claim", claim.id, "entity", cand.subject_id,
                 log, recorded)
        self._add_evidence(claim, src, item, cand, recorded, log)
        return claim

    def _add_evidence(self, claim: Claim, src: Source, item: ExtractedClaim, cand: Candidate,
                      recorded: datetime, log: DecisionLog) -> None:
        self.session.add(ClaimEvidence(
            claim_id=claim.id, source_id=src.id, raw_text=cand.raw_text,
            extraction_confidence=item.extraction_confidence, event_time=cand.valid_from,
            recorded_at=recorded, extraction_method=item.method, hedged=item.hedged,
            span_start=item.span_start, span_end=item.span_end, source_ref=cand.source_ref,
        ))
        self.session.flush()
        self.session.refresh(claim, ["evidence"])
        add_edge(self.session, EdgeType.SUPPORTS, "source", src.id, "claim", claim.id,
                 log, recorded)

    def _clip(self, old: Claim, clip_to: datetime, successor: Claim, log: DecisionLog,
              recorded: datetime) -> None:
        """Close an older claim's window because `successor` takes over at `clip_to`."""
        old.valid_to = clip_to
        if old.status == ClaimStatus.ACTIVE.value:
            old.status = ClaimStatus.SUPERSEDED.value
        old.superseded_by_id = successor.id
        add_edge(self.session, EdgeType.SUPERSEDES, "claim", successor.id, "claim", old.id,
                 log, recorded)

    def _apply_refine(self, claim: Claim, target: Claim, log: DecisionLog,
                      recorded: datetime) -> None:
        claim.refines_id = target.id
        if target.status == ClaimStatus.ACTIVE.value:
            target.status = ClaimStatus.REFINED.value
        if target.valid_to is not None and claim.valid_to is None:
            # Refining a historical claim: the refinement covers the same closed period.
            claim.valid_to = target.valid_to
            if target.superseded_by_id is not None:
                claim.superseded_by_id = target.superseded_by_id
                claim.status = ClaimStatus.SUPERSEDED.value
        add_edge(self.session, EdgeType.REFINES, "claim", claim.id, "claim", target.id,
                 log, recorded)

    def _prior_status(self, claim: Claim) -> str:
        """Status a claim had before it became contested (to restore on resolution)."""
        if claim.status != ClaimStatus.CONTESTED.value:
            return claim.status
        earlier = self.session.scalars(
            select(Conflict).where(Conflict.claim_a_id == claim.id).order_by(Conflict.id)
        ).first()
        return earlier.prior_status_a if earlier else ClaimStatus.ACTIVE.value

    def _apply_contradict(self, claim: Claim, targets: list[Claim], log: DecisionLog,
                          recorded: datetime) -> None:
        claim.status = ClaimStatus.CONTESTED.value
        if claim.valid_to is None and targets[0].valid_to is not None:
            claim.valid_to = targets[0].valid_to  # disputes the same closed period
        for target in targets:
            self.session.add(Conflict(
                claim_a_id=target.id, claim_b_id=claim.id, status=ConflictStatus.OPEN.value,
                prior_status_a=self._prior_status(target), detected_at=recorded,
                decision_id=log.id,
            ))
            target.status = ClaimStatus.CONTESTED.value
            add_edge(self.session, EdgeType.CONTRADICTS, "claim", claim.id, "claim", target.id,
                     log, recorded)
        self.session.flush()

    def _apply_insertion(self, claim: Claim, plan: InsertionPlan, log: DecisionLog,
                         recorded: datetime) -> list[Claim]:
        """Insert `claim` into its slot's timeline. Returns other claims that changed."""
        changed: list[Claim] = []
        resume, resume_source, resume_successor_id = plan.resume, None, None
        if resume is not None:
            resume_source = self.session.get(Claim, resume.source_claim_id)
            if resume_source.status not in (ClaimStatus.ACTIVE.value,
                                            ClaimStatus.SUPERSEDED.value):
                resume = None  # do not clone a contested or refined claim
            else:
                resume_successor_id = resume_source.superseded_by_id

        for claim_id, clip_to in plan.clip:
            old = self.session.get(Claim, claim_id)
            self._clip(old, clip_to, claim, log, recorded)
            changed.append(old)
        claim.supersedes_id = plan.predecessor_id
        claim.valid_to = plan.valid_to

        if resume is not None:
            continuation = self._resume_claim(resume_source, claim, resume.valid_from,
                                              resume.valid_to, resume_successor_id, log, recorded)
            claim.superseded_by_id = continuation.id
            claim.status = ClaimStatus.SUPERSEDED.value
            changed.append(continuation)
        elif plan.successor_id is not None:
            successor = self.session.get(Claim, plan.successor_id)
            claim.superseded_by_id = successor.id
            claim.status = ClaimStatus.SUPERSEDED.value
            if successor.supersedes_id in (None, plan.predecessor_id):
                successor.supersedes_id = claim.id
            add_edge(self.session, EdgeType.SUPERSEDES, "claim", successor.id, "claim", claim.id,
                     log, recorded)
        self.session.flush()
        return changed

    def _resume_claim(self, original: Claim, inserted: Claim, valid_from: datetime,
                      valid_to: datetime | None, successor_id: int | None, log: DecisionLog,
                      recorded: datetime) -> Claim:
        """Create the continuation of `original` after a bounded insert ends."""
        continuation = Claim(
            subject_entity_id=original.subject_entity_id, predicate=original.predicate,
            object_value=original.object_value, object_type=original.object_type,
            raw_text=original.raw_text, context=dict(original.context or {}),
            context_key=original.context_key, valid_from=valid_from, valid_to=valid_to,
            recorded_at=recorded,
            status=(ClaimStatus.ACTIVE if valid_to is None else ClaimStatus.SUPERSEDED).value,
            confidence=original.confidence, source_id=original.source_id,
            supersedes_id=inserted.id,
            superseded_by_id=successor_id if valid_to is not None else None,
        )
        self.session.add(continuation)
        self.session.flush()
        for evidence in original.evidence:
            self.session.add(copy_evidence(evidence, continuation.id))
            add_edge(self.session, EdgeType.SUPPORTS, "source", evidence.source_id,
                     "claim", continuation.id, log, recorded)
        for dependency in self.dependencies.dependencies_of(original.id):
            self.dependencies.add(continuation, dependency.on_entity_id, dependency.on_predicate,
                                  dependency.operator, dependency.value, recorded)
        self.session.flush()
        self.session.refresh(continuation, ["evidence"])
        add_edge(self.session, EdgeType.ABOUT, "claim", continuation.id, "entity",
                 continuation.subject_entity_id, log, recorded)
        add_edge(self.session, EdgeType.DERIVED_FROM, "claim", continuation.id, "claim",
                 original.id, log, recorded)
        add_edge(self.session, EdgeType.SUPERSEDES, "claim", continuation.id, "claim",
                 inserted.id, log, recorded)
        if successor_id is not None and valid_to is not None:
            successor = self.session.get(Claim, successor_id)
            successor.supersedes_id = continuation.id
            add_edge(self.session, EdgeType.SUPERSEDES, "claim", successor.id, "claim",
                     continuation.id, log, recorded)
        return continuation

    # -- conflict resolution --------------------------------------------------

    def resolve_conflict(self, conflict_id: int, resolution: str, note: str | None = None,
                         commit: bool = True, *, rule: str = "manual_resolution",
                         at: datetime | None = None,
                         explanation: str | None = None) -> DecisionLog:
        """Settle an open conflict by hand (or, with `rule` and `explanation`, by policy).

        keep_a: the existing claim wins; the incoming one is retracted.
        keep_b: the incoming claim wins and takes the existing claim's place in
                the timeline; the existing one is retracted.
        keep_both: both are believed (they turned out to be compatible).
        The losing claim is kept as a retracted record, never deleted.

        A retracted claim is out of every other conflict too: its other open conflicts
        are closed in favour of their other claim, each with its own decision log
        (CASCADE_RULE). A claim that is already retracted can never be kept.
        """
        if resolution not in RESOLUTIONS:
            raise ValueError(f"resolution must be one of {RESOLUTIONS}")
        conflict = self.session.get(Conflict, conflict_id)
        if conflict is None:
            raise LookupError(f"conflict {conflict_id} not found")
        if conflict.status != ConflictStatus.OPEN.value:
            raise ValueError(f"conflict {conflict_id} is already resolved")

        now = at or self.clock.now()
        a = self.session.get(Claim, conflict.claim_a_id)
        b = self.session.get(Claim, conflict.claim_b_id)
        kept = {"keep_a": [a], "keep_b": [b], "keep_both": [a, b]}[resolution]
        for claim in kept:
            if claim.status == ClaimStatus.RETRACTED.value:
                raise ValueError(f"claim #{claim.id} ('{claim.object_value}') was already "
                                 "retracted by another resolution and cannot be kept")
        before = {str(a.id): a.confidence, str(b.id): b.confidence}
        conflict.status = ConflictStatus.RESOLVED.value
        conflict.resolution, conflict.note, conflict.resolved_at = resolution, note, now
        self.session.flush()

        log = DecisionLog(
            action=Action.RESOLVE.value, rule=rule, reason="",
            affected_claim_ids=[a.id, b.id], confidence_before=before, confidence_after={},
            recorded_at=now,
        )
        self.session.add(log)
        self.session.flush()

        def restore(claim: Claim, status: str) -> None:
            still_contested = conf.open_opponents(self.session, claim)
            claim.status = ClaimStatus.CONTESTED.value if still_contested else status

        def retract(claim: Claim) -> None:
            claim.status = ClaimStatus.RETRACTED.value
            claim.retracted_at = now

        if resolution == "keep_a":
            retract(b)
            restore(a, conflict.prior_status_a)
            outcome = f"kept claim #{a.id} ('{a.object_value}'), retracted #{b.id}"
        elif resolution == "keep_b":
            b.valid_to, b.supersedes_id = a.valid_to, a.supersedes_id
            b.superseded_by_id = a.superseded_by_id
            for neighbour in self.session.scalars(select(Claim).where(
                    or_(Claim.supersedes_id == a.id, Claim.superseded_by_id == a.id))):
                if neighbour.id == b.id:
                    continue
                if neighbour.supersedes_id == a.id:
                    neighbour.supersedes_id = b.id
                if neighbour.superseded_by_id == a.id:
                    neighbour.superseded_by_id = b.id
            retract(a)
            restore(b, conflict.prior_status_a)
            outcome = f"kept claim #{b.id} ('{b.object_value}'), retracted #{a.id}"
        else:
            restore(a, conflict.prior_status_a)
            restore(b, ClaimStatus.ACTIVE.value)
            add_edge(self.session, EdgeType.COEXISTS_WITH, "claim", b.id, "claim", a.id, log, now)
            outcome = f"kept both claims #{a.id} and #{b.id}"

        loser = {"keep_a": b, "keep_b": a}.get(resolution)
        cascade = self._close_conflicts_of(loser, conflict, now) if loser else []

        how = f"automatically ({explanation})" if explanation else "by hand"
        closed = ", ".join(f"#{c.id}" for c, _, _ in cascade)
        log.reason = f"conflict #{conflict.id} resolved {how}: {outcome}" + (
            f" ({note})" if note else "") + (
            f"; also closed conflict(s) {closed}, which involved the retracted claim"
            if cascade else "")
        # A claim left by a cascade is recorded against the decision that closed its
        # conflict; the claims of the resolved conflict against the resolution itself.
        for _, other, cascade_log in cascade:
            conf.recompute(self.session, other)
            snapshot(self.session, other, cascade_log, now)
            cascade_log.confidence_after = {str(other.id): other.confidence}
        touched = {a.id: a, b.id: b}
        for member in (a, b):
            for opponent in conf.open_opponents(self.session, member):
                touched.setdefault(opponent.id, opponent)
        for member in touched.values():
            conf.recompute(self.session, member)
            snapshot(self.session, member, log, now)
        log.confidence_after = {str(i): c.confidence for i, c in sorted(touched.items())}
        self.dependencies.reevaluate_slot(a.subject_entity_id, a.predicate, now, now)
        if commit:
            self.session.commit()
        return log

    def _close_conflicts_of(self, loser: Claim, resolved: Conflict,
                            now: datetime) -> list[tuple[Conflict, Claim, DecisionLog]]:
        """Close the other open conflicts of a claim that `resolved` just retracted.

        Each is resolved in favour of its other claim, which stays contested only if it
        still has open conflicts of its own. No timeline change: the other claim did not
        win against anyone, it just no longer competes with the retracted one.
        """
        closed = []
        for other_conflict in self.session.scalars(select(Conflict).where(
                Conflict.status == ConflictStatus.OPEN.value,
                or_(Conflict.claim_a_id == loser.id, Conflict.claim_b_id == loser.id),
        ).order_by(Conflict.id)).all():
            other_is_a = other_conflict.claim_b_id == loser.id
            other = self.session.get(
                Claim, other_conflict.claim_a_id if other_is_a else other_conflict.claim_b_id)
            other_conflict.status = ConflictStatus.RESOLVED.value
            other_conflict.resolution = "keep_a" if other_is_a else "keep_b"
            other_conflict.resolved_at = now
            other_conflict.note = (f"closed: claim #{loser.id} was retracted when conflict "
                                   f"#{resolved.id} was resolved")
            self.session.flush()
            prior = (other_conflict.prior_status_a if other_is_a
                     else ClaimStatus.ACTIVE.value)
            other.status = (ClaimStatus.CONTESTED.value
                            if conf.open_opponents(self.session, other) else prior)
            log = DecisionLog(
                action=Action.RESOLVE.value, rule=CASCADE_RULE,
                reason=(f"conflict #{other_conflict.id} closed: claim #{loser.id} "
                        f"('{loser.object_value}') was retracted when conflict "
                        f"#{resolved.id} was resolved, so it no longer competes with claim "
                        f"#{other.id} ('{other.object_value}'), which is now {other.status}"),
                affected_claim_ids=[loser.id, other.id],
                confidence_before={str(other.id): other.confidence}, confidence_after={},
                recorded_at=now,
            )
            self.session.add(log)
            self.session.flush()
            closed.append((other_conflict, other, log))
        return closed
