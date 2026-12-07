"""Optional LLM-backed extraction and conflict judgment.

Enabled only through environment variables (see extraction/__init__.py).
The model id is always read from MEMORYMESH_LLM_MODEL; no default is baked in.

Safety properties:
- LLMExtractor falls back to the rule-based extractor on any failure or
  malformed output, so ingestion never depends on the network. It also falls back
  for each clause the model's claims do not cover, so a skipped fact is read by the
  rules or reported as not understood, never counted as understood (Decision 63).
- LLMConflictJudge answers UNSURE on any failure, which leaves the rule
  engine's own decision in place.

The HTTP call is injectable (`post`) so the parsing logic is tested offline.
The live API calls themselves are not covered by the test suite.
"""

from __future__ import annotations

import json
import re
from datetime import datetime
from typing import Callable, Protocol

from memorymesh.core.predicates import REGISTRY, PredicateRegistry
from memorymesh.core.timeutil import to_naive_utc
from memorymesh.extraction.base import (
    DependencyCondition, ExtractedClaim, Extractor, Segment, Verdict, extract_segments,
)
from memorymesh.extraction.rule_based import RuleBasedExtractor

PostFn = Callable[[str, dict, dict], dict]  # (url, headers, json_body) -> parsed JSON


def _http_post(url: str, headers: dict, body: dict) -> dict:
    import httpx

    response = httpx.post(url, headers=headers, json=body, timeout=60)
    response.raise_for_status()
    return response.json()


def parse_json_object(text: str) -> dict:
    """Parse a JSON object from model output, tolerating code fences and stray prose."""
    cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", text.strip())
    try:
        value = json.loads(cleaned)
    except json.JSONDecodeError:
        start, end = cleaned.find("{"), cleaned.rfind("}")
        if start == -1 or end <= start:
            raise
        value = json.loads(cleaned[start: end + 1])
    if not isinstance(value, dict):
        raise ValueError("expected a JSON object")
    return value


class LLMClient(Protocol):
    def complete_json(self, system: str, user: str) -> dict: ...


class AnthropicClient:
    URL = "https://api.anthropic.com/v1/messages"

    def __init__(self, api_key: str, model: str, post: PostFn | None = None):
        self.api_key, self.model, self._post = api_key, model, post or _http_post

    def complete_json(self, system: str, user: str) -> dict:
        headers = {"x-api-key": self.api_key, "anthropic-version": "2023-06-01"}
        body = {"model": self.model, "max_tokens": 1024, "system": system,
                "messages": [{"role": "user", "content": user}]}
        data = self._post(self.URL, headers, body)
        text = "".join(b.get("text", "") for b in data["content"] if b.get("type") == "text")
        return parse_json_object(text)


class OpenAIClient:
    URL = "https://api.openai.com/v1/chat/completions"

    def __init__(self, api_key: str, model: str, post: PostFn | None = None):
        self.api_key, self.model, self._post = api_key, model, post or _http_post

    def complete_json(self, system: str, user: str) -> dict:
        headers = {"Authorization": f"Bearer {self.api_key}"}
        body = {"model": self.model, "response_format": {"type": "json_object"},
                "messages": [{"role": "system", "content": system},
                             {"role": "user", "content": user}]}
        data = self._post(self.URL, headers, body)
        return parse_json_object(data["choices"][0]["message"]["content"])


EXTRACTION_SYSTEM = """You extract atomic factual claims from text for a memory system.
Return only a JSON object: {{"claims": [...]}}. Each claim has:
  "subject": entity name as written,
  "subject_type": "system" | "person" | "thing",
  "predicate": one of the known predicates if it fits, else a short snake_case name,
  "object": the value (for versions, digits only, e.g. "3.12"),
  "context": object of scoping keys such as {{"environment": "staging"}}, or {{}},
  "valid_from": ISO date the fact started to hold, or null if not stated,
  "valid_to": ISO date it stopped holding, or null,
  "confidence": 0..1, lower if the text is hedged or ambiguous,
  "hedged": true if the text is uncertain ("maybe", "I think"), else false,
  "negated": true if the text says the fact does not or no longer holds
     ("no longer uses Python 3.9": object "3.9", negated true), else false,
  "dependencies": list of {{"predicate", "operator", "value"}} conditions the claim
     relies on (e.g. "requires Python <= 3.11"), or [].
Known predicates: {predicates}.
Return {{"claims": []}} if the text states no fact."""

JUDGE_SYSTEM = """Two statements are about the same subject and attribute.
Decide whether both can be true for the same period.
Return only JSON: {"verdict": "contradictory" | "compatible" | "unsure"}."""


class LLMExtractor:
    """Extractor that asks an LLM, with the rule-based extractor as a safety net."""

    name = "llm"

    def __init__(
        self,
        client: LLMClient,
        registry: PredicateRegistry = REGISTRY,
        fallback: Extractor | None = None,
    ):
        self.client = client
        self.registry = registry
        self.fallback = fallback or RuleBasedExtractor()

    def extract_segments(self, text: str, reference_time: datetime | None = None):
        """The LLM reads the whole text once; the fallback's splitter cuts it into clauses.

        Each model claim goes to the first clause that names its value, else its subject,
        else the first clause. A clause with no model claim keeps the fallback's own
        result for it: claims read by the rules (method "fallback"), or "not understood"
        with a reason. So a fact the model skipped is never reported as understood
        (Decision 63). With no model claims at all, every clause is the fallback's.
        """
        claims = self._ask(text, reference_time)
        segments = extract_segments(self.fallback, text, reference_time)
        covered: dict[int, list[ExtractedClaim]] = {}
        for claim in claims:
            covered.setdefault(clause_of(claim, segments), []).append(claim)
        result = []
        for index, segment in enumerate(segments):
            if index in covered:
                result.append(Segment(segment.text, segment.start, segment.end, covered[index]))
                continue
            for claim in segment.claims:
                claim.method = "fallback"
            result.append(segment)
        return result

    def extract(self, text: str, reference_time: datetime | None = None) -> list[ExtractedClaim]:
        return [c for segment in self.extract_segments(text, reference_time)
                for c in segment.claims]

    def _ask(self, text: str, reference_time: datetime | None) -> list[ExtractedClaim]:
        try:
            system = EXTRACTION_SYSTEM.format(predicates=", ".join(self.registry.names()))
            reference = f"Reference date: {reference_time.date()}\n" if reference_time else ""
            data = self.client.complete_json(system, f"{reference}Text: {text}")
            claims = [self._to_claim(item, text) for item in data.get("claims", [])]
            claims = [c for c in claims if c is not None]
        except Exception:
            claims = []
        return claims

    @staticmethod
    def _to_claim(item: dict, text: str) -> ExtractedClaim | None:
        subject, predicate = item.get("subject"), item.get("predicate")
        value = item.get("object")
        if not subject or not predicate or value in (None, ""):
            return None
        try:
            confidence = min(1.0, max(0.0, float(item.get("confidence", 0.8))))
        except (TypeError, ValueError):
            confidence = 0.8
        dependencies = [
            DependencyCondition(predicate=d["predicate"], operator=d["operator"],
                                value=str(d["value"]), entity=d.get("entity"))
            for d in item.get("dependencies") or []
            if isinstance(d, dict) and {"predicate", "operator", "value"} <= d.keys()
        ]
        return ExtractedClaim(
            subject=str(subject), subject_type=str(item.get("subject_type") or "thing"),
            predicate=str(predicate), object_value=str(value),
            context={str(k): str(v) for k, v in (item.get("context") or {}).items()},
            valid_from=to_naive_utc(item.get("valid_from")),
            valid_to=to_naive_utc(item.get("valid_to")),
            extraction_confidence=confidence, dependencies=dependencies, raw_text=text,
            hedged=bool(item.get("hedged", False)), negated=bool(item.get("negated", False)),
            method="llm",
        )


def mentions(text: str, term: str) -> bool:
    """`term` appears in `text` as whole words, ignoring case."""
    term = term.strip().casefold()
    return bool(term) and re.search(rf"(?<!\w){re.escape(term)}(?!\w)",
                                    text.casefold()) is not None


def clause_of(claim: ExtractedClaim, segments: list[Segment]) -> int:
    """Index of the clause a model claim came from: the first that names its value,
    else the first that names its subject, else the first clause."""
    for term in (claim.object_value, claim.subject):
        for index, segment in enumerate(segments):
            if mentions(segment.text, term):
                return index
    return 0


class AnthropicExtractor(LLMExtractor):
    name = "anthropic"

    def __init__(self, api_key: str, model: str, post: PostFn | None = None, **kwargs):
        super().__init__(AnthropicClient(api_key, model, post), **kwargs)


class OpenAIExtractor(LLMExtractor):
    name = "openai"

    def __init__(self, api_key: str, model: str, post: PostFn | None = None, **kwargs):
        super().__init__(OpenAIClient(api_key, model, post), **kwargs)


class LLMConflictJudge:
    """Tie-breaker: can two conflicting-looking statements both be true?"""

    def __init__(self, client: LLMClient):
        self.client = client

    def judge(self, new_statement: str, existing_statement: str) -> Verdict:
        try:
            data = self.client.complete_json(
                JUDGE_SYSTEM, f"Existing: {existing_statement}\nNew: {new_statement}")
            return Verdict(str(data.get("verdict", "")).lower())
        except Exception:
            return Verdict.UNSURE
