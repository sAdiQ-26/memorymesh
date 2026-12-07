"""Text embeddings behind an interface.

Default: HashingEmbedder, a local character n-gram hashing vectoriser that
needs no model download and no API key. It captures surface similarity, not
meaning. Set MEMORYMESH_EMBEDDINGS=openai (with OPENAI_API_KEY and
MEMORYMESH_EMBEDDING_MODEL) to use real embeddings instead.
"""

from __future__ import annotations

import math
import os
import re
import weakref
import zlib
from typing import Callable, Protocol


class Embedder(Protocol):
    def embed(self, texts: list[str]) -> list[list[float]]: ...

    def similarity(self, a: str, b: str) -> float: ...

    def most_similar(self, query: str, options: list[str]) -> tuple[int | None, float]: ...


def cosine(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    norm = math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(y * y for y in b))
    return dot / norm if norm else 0.0


# Vectors of single words, one dictionary per embedder object. A search embeds only the
# words it has not seen before (Decision 60). Bounded: when full, it starts again empty.
WORD_CACHE_LIMIT = 50_000
_WORD_VECTORS: weakref.WeakKeyDictionary = weakref.WeakKeyDictionary()


def word_vectors(embedder, words: list[str]) -> dict[str, list[float]]:
    """The embedder's vector for each word, embedding each word once and keeping it."""
    cache = _WORD_VECTORS.setdefault(embedder, {})
    missing = [word for word in dict.fromkeys(words) if word not in cache]
    if missing:
        vectors = embedder.embed(missing)  # may raise; nothing is cached then
        if len(cache) + len(missing) > WORD_CACHE_LIMIT:
            cache.clear()
        cache.update(zip(missing, vectors))
    return {word: cache[word] for word in words}


class _EmbedderBase:
    def embed(self, texts: list[str]) -> list[list[float]]:  # pragma: no cover - abstract
        raise NotImplementedError

    def similarity(self, a: str, b: str) -> float:
        va, vb = self.embed([a, b])
        return cosine(va, vb)

    def most_similar(self, query: str, options: list[str]) -> tuple[int | None, float]:
        if not options:
            return None, 0.0
        vectors = self.embed([query] + options)
        scores = [cosine(vectors[0], v) for v in vectors[1:]]
        best = max(range(len(scores)), key=scores.__getitem__)
        return best, scores[best]


class HashingEmbedder(_EmbedderBase):
    """Bag of words plus character trigrams, hashed into a fixed-size vector."""

    def __init__(self, dim: int = 512):
        self.dim = dim

    def _features(self, text: str) -> list[str]:
        tokens = re.findall(r"[a-z0-9]+", text.lower())
        features = [f"w:{t}" for t in tokens]
        for token in tokens:
            padded = f"^{token}$"
            features.extend(f"c:{padded[i:i + 3]}" for i in range(len(padded) - 2))
        return features

    def embed(self, texts: list[str]) -> list[list[float]]:
        vectors = []
        for text in texts:
            vector = [0.0] * self.dim
            for feature in self._features(text):
                # crc32 is stable across processes, unlike the built-in hash().
                digest = zlib.crc32(feature.encode("utf-8"))
                vector[digest % self.dim] += 1.0 if (digest >> 16) & 1 else -1.0
            norm = math.sqrt(sum(x * x for x in vector))
            vectors.append([x / norm for x in vector] if norm else vector)
        return vectors


class OpenAIEmbedder(_EmbedderBase):
    """Embeddings from the OpenAI API. Not exercised by the offline test suite."""

    URL = "https://api.openai.com/v1/embeddings"

    def __init__(self, api_key: str, model: str, post: Callable | None = None):
        self.api_key, self.model = api_key, model
        self._post = post

    def embed(self, texts: list[str]) -> list[list[float]]:
        headers = {"Authorization": f"Bearer {self.api_key}"}
        payload = {"model": self.model, "input": texts}
        if self._post is not None:
            data = self._post(self.URL, headers, payload)
        else:
            import httpx

            response = httpx.post(self.URL, headers=headers, json=payload, timeout=30)
            response.raise_for_status()
            data = response.json()
        return [item["embedding"] for item in sorted(data["data"], key=lambda d: d["index"])]


def build_embedder() -> Embedder:
    """Pick an embedder from the environment; the local one if nothing is configured."""
    if os.environ.get("MEMORYMESH_EMBEDDINGS", "").lower() == "openai":
        key = os.environ.get("OPENAI_API_KEY")
        model = os.environ.get("MEMORYMESH_EMBEDDING_MODEL")
        if key and model:
            return OpenAIEmbedder(key, model)
    return HashingEmbedder()
