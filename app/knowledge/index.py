"""In-memory search index per site, loaded from the database and cached.

Holds the embedding matrix (dense retrieval) and a BM25 index (keyword retrieval).
For larger deployments this class is the single place to swap in pgvector / Qdrant.
"""
from __future__ import annotations

import logging

import threading
from dataclasses import dataclass
from datetime import date

import numpy as np
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import Chunk, Page
from app.knowledge.bm25 import BM25
from app.knowledge.embeddings import Embedder


log = logging.getLogger(__name__)
MIN_CALIBRATION_PASSAGES = 40  # enough for thousands of passage pairs from different pages


def _calibrate(embedder: Embedder, matrix: np.ndarray, urls: list[str]) -> tuple[float, float] | None:
    """How similar do two passages from different pages look to this model, on THIS site? That median is
    "unrelated" (0%). Returns the site's scale, or None when there are too few pages to tell."""
    from app.knowledge.embeddings import scale_from_unrelated

    rng = np.random.default_rng(0)
    n = len(urls)
    if n < MIN_CALIBRATION_PASSAGES or len(set(urls)) < 5:
        return None
    if (embedder.name or "").startswith("hashing"):
        return None  # the offline test embedder has no meaning to measure: it keeps its fixed scale
    i, j = rng.integers(0, n, 6000), rng.integers(0, n, 6000)
    keep = np.array([urls[a] != urls[b] for a, b in zip(i, j)])
    if keep.sum() < 300:
        return None
    m = matrix / np.maximum(np.linalg.norm(matrix, axis=1, keepdims=True), 1e-9)
    sims = (m[i[keep]] * m[j[keep]]).sum(axis=1)
    floor, ceiling = scale_from_unrelated(float(np.median(sims)))
    log.info("relevance scale for %s: unrelated passages score about %.2f (0%%), strong matches %.2f (100%%)",
             embedder.name, floor, ceiling)
    return floor, ceiling


@dataclass
class IndexedChunk:
    id: str
    text: str
    url: str
    page_title: str
    heading: str
    topic: str | None
    audience: str | None
    valid_until: str | None
    language: str
    source: str = "site"  # "site" (crawled) or "kb" (knowledge base: uploaded files, hand-written answers)
    is_pdf: bool = False  # a PDF linked from the site (not a page of the site itself)
    page_id: str = ""
    origin: str | None = None  # "ai": search helper written by the AI (see Chunk.origin)


class SiteIndex:
    def __init__(self, site_id: str, chunks: list[IndexedChunk], matrix: np.ndarray, bm25: BM25,
                 ctx_matrix: np.ndarray | None = None, ctx_bm25: BM25 | None = None):
        self.site_id = site_id
        self.chunks = chunks
        self.matrix = matrix
        self.bm25 = bm25
        # contextual retrieval: the same passages with the AI's placing sentence (None: not learned yet)
        self.ctx_matrix = ctx_matrix
        self.ctx_bm25 = ctx_bm25
        self.is_kb = np.array([c.source == "kb" for c in chunks], dtype=bool)
        self.is_pdf = np.array([c.is_pdf for c in chunks], dtype=bool)
        self.page_text: dict[str, list[int]] = {}  # page id -> its own passages (not the AI questions)
        for i, c in enumerate(chunks):
            if c.origin != "ai":
                self.page_text.setdefault(c.page_id, []).append(i)
        self.has_ai = any(c.origin == "ai" for c in chunks)
        # What the AI learned (page questions, knowledge card): left out for "before learning" measurements
        self.is_learned = np.array([c.origin == "ai" or c.topic == "profile" for c in chunks], dtype=bool)
        self.site_scale: tuple[float, float] | None = None  # measured on this site (None: too few pages)

    @property
    def scale(self) -> tuple[float, float] | None:
        """This site's relevance scale (None: the model's known scale)."""
        return self.site_scale

    def __len__(self) -> int:
        return len(self.chunks)

    @classmethod
    def build(cls, session: Session, site_id: str, embedder: Embedder) -> "SiteIndex":
        rows = session.execute(select(Chunk, Page.content_type).join(Page, Chunk.page_id == Page.id)
                               .where(Chunk.site_id == site_id).order_by(Chunk.url, Chunk.position)).all()
        today = date.today().isoformat()
        chunks, vectors, ctx_vectors, contexts = [], [], [], []
        other_models: dict[str, int] = {}
        for r, content_type in rows:
            if content_type == "pdf":
                continue  # a file crawled by an older version: only pages and uploaded files are used
            if r.valid_until and r.valid_until < today:
                continue  # expired information is never used for answers
            if r.embedding is None or r.embedding_model != embedder.name:
                other_models[r.embedding_model or "?"] = other_models.get(r.embedding_model or "?", 0) + 1
                continue  # stale embedding from another model: re-ingest the site
            chunks.append(IndexedChunk(r.id, r.text, r.url, r.page_title, r.heading, r.topic, r.audience, r.valid_until,
                                       r.language, "kb" if content_type in ("faq", "upload") else "site",
                                       content_type == "pdf", r.page_id, r.origin))
            vectors.append(np.frombuffer(r.embedding, dtype=np.float32))
            ctx_ok = r.ctx_embedding is not None and r.context
            ctx_vectors.append(np.frombuffer(r.ctx_embedding, dtype=np.float32) if ctx_ok else vectors[-1])
            contexts.append(r.context if ctx_ok else "")
        if other_models:
            used = ", ".join(f"{m} ({n})" for m, n in other_models.items())
            log.warning("%s: %d passages were scanned with another embedding model [%s] but the bot now uses "
                        "%s, so they are ignored%s. Set the embedding model in .env back (OPENAI_EMBEDDING_MODEL) "
                        "or scan the site again.", site_id, sum(other_models.values()), used, embedder.name,
                        " and the bot will answer that nothing was found" if not chunks else "")
        matrix = np.stack(vectors) if vectors else np.zeros((0, embedder.dim), dtype=np.float32)
        site_scale = _calibrate(embedder, matrix, [c.url for c in chunks])
        bm25 = BM25([f"{c.page_title} {c.heading} {c.text}" for c in chunks])
        ctx_matrix = ctx_bm25 = None
        if any(contexts):
            ctx_matrix = np.stack(ctx_vectors)
            ctx_bm25 = BM25([f"{c.page_title} {c.heading} {x} {c.text}" for c, x in zip(chunks, contexts)])
        idx = cls(site_id, chunks, matrix, bm25, ctx_matrix, ctx_bm25)
        idx.site_scale = site_scale
        return idx


class IndexCache:
    def __init__(self):
        self._lock = threading.Lock()
        self._cache: dict[str, SiteIndex] = {}

    def get(self, session: Session, site_id: str, embedder: Embedder) -> SiteIndex:
        with self._lock:
            idx = self._cache.get(site_id)
        if idx is None:
            idx = SiteIndex.build(session, site_id, embedder)
            with self._lock:
                self._cache[site_id] = idx
        return idx

    def invalidate(self, site_id: str | None = None) -> None:
        with self._lock:
            if site_id is None:
                self._cache.clear()
            else:
                self._cache.pop(site_id, None)


index_cache = IndexCache()
