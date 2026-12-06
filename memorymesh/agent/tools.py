"""A thin tool layer an agent can call: remember, recall, explain.

MemoryMesh is the memory, not the agent. These three functions wrap
IngestionPipeline.ingest and QueryService.ask and return plain dictionaries,
so they can be exposed to an LLM as tools (see TOOL_SPECS) or called from a
script. Nothing here decides anything: the rules in engine/rules.py do.
"""

from __future__ import annotations

from datetime import date, datetime

from sqlalchemy.orm import Session

from memorymesh.api.serializers import decisions_for_claim
from memorymesh.core.models import Claim, SourceKind
from memorymesh.core.timeutil import Clock, fmt
from memorymesh.engine.pipeline import IngestionPipeline, SourceInput
from memorymesh.extraction.base import Extractor
from memorymesh.retrieval.query import QueryService

TOOL_SPECS = [
    {
        "name": "remember",
        "description": "Store a statement in long-term memory. The memory decides whether it "
                       "adds, corroborates, supersedes, contradicts or is rejected, and says why. "
                       "Sentences it could not understand are listed in 'not_understood' "
                       "(nothing was stored for them).",
        "input_schema": {
            "type": "object",
            "properties": {
                "text": {"type": "string", "description": "One or more factual sentences."},
                "source": {"type": "string", "description": "Who said it, e.g. 'deploy log'."},
                "kind": {"type": "string", "enum": [k.value for k in SourceKind],
                         "description": "Kind of source; sets its default reliability."},
                "when": {"type": "string", "description": "ISO date the fact started to hold."},
            },
            "required": ["text", "source"],
        },
    },
    {
        "name": "recall",
        "description": "Ask the memory a question. Answers carry the value, validity window, "
                       "confidence, sources, open conflicts and rejected challengers.",
        "input_schema": {
            "type": "object",
            "properties": {"question": {"type": "string"}},
            "required": ["question"],
        },
    },
    {
        "name": "explain",
        "description": "Explain one stored claim: its sources and every decision that created "
                       "or changed it.",
        "input_schema": {
            "type": "object",
            "properties": {"claim_id": {"type": "integer"}},
            "required": ["claim_id"],
        },
    },
]


class MemoryTools:
    def __init__(self, session: Session, clock: Clock | None = None,
                 extractor: Extractor | None = None, auto_resolve: bool = False):
        self.session = session
        self.clock = clock or Clock()
        self.pipeline = IngestionPipeline(session, extractor=extractor, clock=self.clock,
                                          auto_resolve=auto_resolve)
        self.query = QueryService(session, clock=self.clock)

    def remember(self, text: str, source: str = "user", kind: str = "user_statement",
                 when: str | date | datetime | None = None) -> dict:
        """Ingest a statement. `when` sets both the event time and the record time."""
        results = self.pipeline.ingest(text, SourceInput(name=source, kind=kind),
                                       event_time=when, recorded_at=when)
        decisions = [{
            "action": r.decision.action, "rule": r.decision.rule, "reason": r.decision.reason,
            "outcome": r.outcome, "segment": r.segment.text if r.segment else None,
            "decision_id": r.decision.id, "claim_id": r.claim.id if r.claim else None,
            "follow_ups": [f"{f.action}: {f.reason}" for f in r.follow_ups],
        } for r in results]
        not_understood = [d["segment"] for d in decisions
                          if d["outcome"] in ("unparsed", "ambiguous")]
        summary = "; ".join(f"{d['action']} ({d['reason']})" for d in decisions)
        return {"decisions": decisions, "summary": summary,
                "not_understood": not_understood,
                "partial": bool(not_understood) and len(not_understood) < len(decisions)}

    def recall(self, question: str) -> dict:
        """Answer a natural-language question from memory."""
        response = self.query.ask(question)
        answers = []
        for answer in response.answers:
            top = answer.answer
            answers.append({
                "subject": answer.subject, "predicate": answer.predicate,
                "found": answer.found, "text": answer.text,
                "value": top.value if top else None,
                "status": top.status if top else None,
                "claim_id": top.claim_id if top else None,
                "confidence": round(top.confidence, 3) if top else None,
                "contested": bool(answer.open_conflicts),
                "uncertainty": answer.uncertainty,
                "evidence": [f"{e.source}: {e.quote}" for e in top.evidence] if top else [],
            })
        history = [f"{h.value} [{fmt(h.valid_from)} to {fmt(h.valid_to)}) {h.status}"
                   for h in response.history]
        if response.abstained:
            text = "Nothing in memory answers that."
        elif history:
            text = "History: " + "; ".join(history)
        else:
            text = " ".join(a["text"] for a in answers if a["found"])
        return {"answers": answers, "history": history, "text": text,
                "abstained": response.abstained, "reason": response.abstain_reason,
                "question_type": response.question_type}

    def explain(self, claim_id: int) -> dict:
        """Provenance and decision history of one claim."""
        claim = self.session.get(Claim, claim_id)
        if claim is None:
            return {"found": False, "text": f"No claim #{claim_id}."}
        sources = sorted({e.source.name for e in claim.evidence})
        decisions = [f"{log.action} ({log.rule}): {log.reason}"
                     for log in decisions_for_claim(self.session, claim_id)]
        text = (f"Claim #{claim.id}: {claim.subject.canonical_name} {claim.predicate} = "
                f"{claim.object_value}, {claim.status}, valid {fmt(claim.valid_from)} to "
                f"{fmt(claim.valid_to)}, confidence {claim.confidence:.2f}, sources: "
                f"{', '.join(sources)}.")
        return {"found": True, "text": text, "sources": sources, "decisions": decisions}

    def call(self, name: str, arguments: dict) -> dict:
        """Dispatch a tool call by name, as an LLM tool-use loop would."""
        if name not in {spec["name"] for spec in TOOL_SPECS}:
            raise ValueError(f"unknown tool '{name}'")
        return getattr(self, name)(**arguments)
