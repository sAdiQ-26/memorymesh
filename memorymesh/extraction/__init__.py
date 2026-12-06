"""Extraction layer. `build_extractor` and `build_judge` read the environment.

MEMORYMESH_EXTRACTOR = rule_based (default) | anthropic | openai
MEMORYMESH_JUDGE     = none (default) | llm
MEMORYMESH_LLM_MODEL = model id, required for any LLM option
ANTHROPIC_API_KEY / OPENAI_API_KEY = key for the chosen provider

If an LLM option is selected but its key or model is missing, the rule-based
extractor is used and no judge is configured.
"""

from __future__ import annotations

import os

from memorymesh.extraction.base import ConflictJudge, Extractor
from memorymesh.extraction.rule_based import RuleBasedExtractor


def _llm_client(provider: str):
    from memorymesh.extraction.llm import AnthropicClient, OpenAIClient

    model = os.environ.get("MEMORYMESH_LLM_MODEL")
    if not model:
        return None
    if provider == "anthropic" and os.environ.get("ANTHROPIC_API_KEY"):
        return AnthropicClient(os.environ["ANTHROPIC_API_KEY"], model)
    if provider == "openai" and os.environ.get("OPENAI_API_KEY"):
        return OpenAIClient(os.environ["OPENAI_API_KEY"], model)
    return None


def build_extractor() -> Extractor:
    choice = os.environ.get("MEMORYMESH_EXTRACTOR", "rule_based").lower()
    if choice in ("anthropic", "openai"):
        client = _llm_client(choice)
        if client is not None:
            from memorymesh.extraction.llm import LLMExtractor

            extractor = LLMExtractor(client)
            extractor.name = choice
            return extractor
    return RuleBasedExtractor()


def build_judge() -> ConflictJudge | None:
    if os.environ.get("MEMORYMESH_JUDGE", "none").lower() != "llm":
        return None
    provider = os.environ.get("MEMORYMESH_EXTRACTOR", "").lower()
    if provider not in ("anthropic", "openai"):
        provider = "anthropic" if os.environ.get("ANTHROPIC_API_KEY") else "openai"
    client = _llm_client(provider)
    if client is None:
        return None
    from memorymesh.extraction.llm import LLMConflictJudge

    return LLMConflictJudge(client)
