"""Embedding providers.

* hashing               - offline, deterministic, no download. Character n-grams + words hashed
                          into a fixed vector. Good enough for demos and tests.
* openai                - OpenAI embeddings API (e.g. text-embedding-3-small, multilingual).
* sentence-transformers - local models such as intfloat/multilingual-e5-small (supports Hebrew).

Every provider maps cosine similarity into a 0..1 "relevance" via `score_floor`/`score_ceiling`,
because raw cosine ranges differ a lot between models. Tune them with evaluation/run_eval.py.
"""
from __future__ import annotations

import logging
import time
import zlib
from collections import OrderedDict
from functools import lru_cache
from typing import Protocol

import httpx
import numpy as np

from app.llm.ratelimit import MAX_ATTEMPTS, MAX_WAIT_SECONDS, RETRY_STATUS, QuotaExhausted, quota_message, retry_delay

from app.config import get_settings
from app.nlp.text import normalize, tokenize

log = logging.getLogger(__name__)


class Embedder(Protocol):
    name: str
    dim: int
    score_floor: float
    score_ceiling: float

    def embed_documents(self, texts: list[str]) -> np.ndarray: ...

    def embed_query(self, text: str) -> np.ndarray: ...


def _l2(m: np.ndarray) -> np.ndarray:
    norms = np.linalg.norm(m, axis=-1, keepdims=True)
    norms[norms == 0] = 1.0
    return (m / norms).astype(np.float32)


class HashingEmbedder:
    name = "hashing-v1"
    score_floor = 0.05
    score_ceiling = 0.55

    def __init__(self, dim: int = 2048):
        self.dim = dim

    def _features(self, text: str) -> list[tuple[str, float]]:
        feats: list[tuple[str, float]] = []
        for tok in tokenize(text):
            feats.append(("w:" + tok, 1.0))
            padded = f"#{tok}#"
            for n in (3, 4):
                for i in range(max(1, len(padded) - n + 1)):
                    feats.append((f"c{n}:" + padded[i:i + n], 0.5))
        return feats

    def _vec(self, text: str) -> np.ndarray:
        v = np.zeros(self.dim, dtype=np.float32)
        for f, w in self._features(normalize(text)):
            h = zlib.crc32(f.encode("utf-8"))
            v[h % self.dim] += w if (h >> 31) & 1 else -w
        return v

    def embed_documents(self, texts: list[str]) -> np.ndarray:
        if not texts:
            return np.zeros((0, self.dim), dtype=np.float32)
        return _l2(np.stack([self._vec(t) for t in texts]))

    def embed_query(self, text: str) -> np.ndarray:
        return self.embed_documents([text])[0]


def _parse_embeddings(payload: dict, expected: int) -> list[list[float]]:
    """Reads an embeddings response. Some OpenAI-compatible services (e.g. Gemini) omit "index",
    so the order of "data" is used then; Gemini's native shape ("embeddings") is accepted too."""
    items = payload.get("data")
    if items is None and "embeddings" in payload:
        items = [{"embedding": e.get("values", e)} if isinstance(e, dict) else {"embedding": e}
                 for e in payload["embeddings"]]
    if not items:
        raise RuntimeError(f"Embedding API returned no vectors: {str(payload)[:300]}")
    if all("index" in d for d in items):
        items = sorted(items, key=lambda d: d["index"])
    vectors = [d["embedding"] for d in items]
    if len(vectors) != expected:
        raise RuntimeError(f"Embedding API returned {len(vectors)} vectors for {expected} texts")
    return vectors


class OpenAIEmbedder:
    score_floor = 0.15
    score_ceiling = 0.65

    def __init__(self, model: str, api_key: str, base_url: str, dimensions: int = 0):
        if not api_key:
            raise RuntimeError("An API key is required for EMBEDDING_PROVIDER=openai (EMBEDDING_API_KEY or OPENAI_API_KEY)")
        # dimensions: keep only the first N numbers of each vector (then normalised again). Models trained for it
        # (gemini-embedding-001: 3072 -> 768, OpenAI text-embedding-3) lose little; the index takes N/full the memory.
        # Part of the name, so changing it embeds the passages again instead of mixing two kinds of vectors.
        self.dimensions = max(0, int(dimensions or 0))
        self.name = f"openai:{model}" + (f"@{self.dimensions}" if self.dimensions else "")
        self.model = model
        self.dim = self.dimensions or 1536
        self._client = httpx.Client(
            base_url=base_url.rstrip("/") + "/", headers={"Authorization": f"Bearer {api_key}"}, timeout=180
        )
        self._cache: OrderedDict[str, np.ndarray] = OrderedDict()

    BATCH = 96
    CACHE_SIZE = 4000

    def _post(self, batch: list[str], patient: bool) -> list[list[float]]:
        # patient=True while scanning (can wait for the per-minute limit); a chat question waits only briefly.
        attempts, max_wait = (MAX_ATTEMPTS, MAX_WAIT_SECONDS) if patient else (2, 5)
        for attempt in range(attempts):
            resp = self._client.post("embeddings", json={"model": self.model, "input": batch})
            if resp.status_code not in RETRY_STATUS:
                break
            wait = retry_delay(resp, attempt)
            if wait > max_wait:
                raise QuotaExhausted(quota_message("Embedding API", resp))
            log.warning("embedding API busy (HTTP %s), retrying in %.0fs", resp.status_code, wait)
            time.sleep(wait)
        else:
            raise QuotaExhausted(quota_message("Embedding API", resp))
        if resp.status_code >= 400:
            raise RuntimeError(f"Embedding API error {resp.status_code}: {resp.text[:500]}")
        return _parse_embeddings(resp.json(), len(batch))

    def _embed(self, texts: list[str], patient: bool = True) -> np.ndarray:
        # Identical texts (the same question embedded by several components) are requested only once.
        missing = list(dict.fromkeys(t for t in texts if t not in self._cache))
        for i in range(0, len(missing), self.BATCH):
            batch = missing[i:i + self.BATCH]
            for t, vec in zip(batch, self._post(batch, patient)):
                if self.dimensions:
                    vec = vec[:self.dimensions]
                self._cache[t] = _l2(np.array([vec], dtype=np.float32))[0]
                if len(self._cache) > self.CACHE_SIZE:
                    self._cache.popitem(last=False)
        m = np.array([self._cache[t] for t in texts], dtype=np.float32)
        self.dim = m.shape[1] if m.size else self.dim
        return m

    def embed_documents(self, texts: list[str]) -> np.ndarray:
        return self._embed(texts) if texts else np.zeros((0, self.dim), dtype=np.float32)

    def embed_query(self, text: str) -> np.ndarray:
        return self._embed([text], patient=False)[0]


class SentenceTransformerEmbedder:
    score_floor = 0.70
    score_ceiling = 0.92

    def __init__(self, model: str):
        from sentence_transformers import SentenceTransformer  # optional dependency

        self.name = f"st:{model}"
        self._model = SentenceTransformer(model)
        self.dim = self._model.get_sentence_embedding_dimension()
        self._e5 = "e5" in model.lower()

    def embed_documents(self, texts: list[str]) -> np.ndarray:
        if self._e5:
            texts = [f"passage: {t}" for t in texts]
        return _l2(np.asarray(self._model.encode(texts, batch_size=32, show_progress_bar=False)))

    def embed_query(self, text: str) -> np.ndarray:
        q = f"query: {text}" if self._e5 else text
        return _l2(np.asarray(self._model.encode([q], show_progress_bar=False)))[0]


@lru_cache
def get_embedder() -> Embedder:
    s = get_settings()
    provider = s.embedding_provider.lower()
    if provider == "openai":
        return OpenAIEmbedder(s.openai_embedding_model, s.embedding_api_key or s.openai_api_key,
                              s.embedding_base_url or s.openai_base_url, s.embedding_dimensions)
    if provider in ("sentence-transformers", "st", "local"):
        return SentenceTransformerEmbedder(s.st_embedding_model)
    if provider != "hashing":
        log.warning("Unknown EMBEDDING_PROVIDER=%s, using hashing", provider)
    return HashingEmbedder()


# Measured per SITE from its own passages (see SiteIndex.build): models differ a lot in how similar two
# UNRELATED texts look (bge-m3 about 0.45, OpenAI text-embedding-3 about 0.2), so a fixed scale would call
# everything "relevant" with some models. Each site keeps its own scale on its index: one bot's
# measurement never changes another bot's scores.
CALIBRATION: dict[str, tuple[float, float]] = {}  # kept only for old callers; the index holds the real scale
CALIBRATION_SPAN = 0.33
# Before a site has enough passages to measure: known scales of common models (by name).
MODEL_SCALES: list[tuple[str, tuple[float, float]]] = [
    ("bge-m3", (0.45, 0.78)),
    ("multilingual-e5", (0.72, 0.90)),
    ("text-embedding-3", (0.15, 0.55)),
]


def scale_from_unrelated(unrelated_median: float) -> tuple[float, float]:
    floor = float(min(0.85, max(0.0, unrelated_median)))
    return floor, floor + CALIBRATION_SPAN


def calibrate(name: str, unrelated_median: float) -> tuple[float, float]:
    CALIBRATION[name] = scale_from_unrelated(unrelated_median)
    return CALIBRATION[name]


def default_scale(embedder: Embedder) -> tuple[float, float]:
    if embedder.name in CALIBRATION:  # set by hand (tests) or by the old per-model behaviour
        return CALIBRATION[embedder.name]
    name = (embedder.name or "").lower()
    for key, scale in MODEL_SCALES:
        if key in name:
            return scale
    return embedder.score_floor, embedder.score_ceiling


def to_unit_relevance(cos: np.ndarray | float, embedder: Embedder,
                      scale: tuple[float, float] | None = None) -> np.ndarray | float:
    """Cosine similarity -> 0..1 relevance, on the site's own scale when it has one."""
    floor, ceiling = scale or default_scale(embedder)
    span = max(1e-6, ceiling - floor)
    return np.clip((np.asarray(cos) - floor) / span, 0.0, 1.0)
