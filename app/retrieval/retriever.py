"""The search: Reciprocal Rank Fusion of meaning (embeddings) and words (BM25) over every wording of the
question, then the re-ranker as the judge (see Retriever).

Without a re-ranker, the gate reads an absolute relevance:
    0.55 * meaning relevance (cosine rescaled to 0..1 on the site's scale)
  + 0.45 * word coverage (IDF-weighted share of the question's words found in the passage)
Both parts are absolute (not relative to the other candidates), so it can be compared with a fixed
threshold to decide whether the site contains an answer at all.
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from functools import lru_cache

import numpy as np
from sqlalchemy.orm import Session

from app.config import get_settings
from app.knowledge.embeddings import Embedder, get_embedder, to_unit_relevance
from app.knowledge.index import IndexedChunk, index_cache

log = logging.getLogger(__name__)

DENSE_WEIGHT = 0.55
SPARSE_WEIGHT = 0.45
PDF_WEIGHT = 0.85   # PDFs linked from the site rank below the site's own pages of similar relevance
KB_PRIORITY = 1.25  # "knowledge base first": its passages outrank site passages of similar relevance
# A passage in another language than the question ranks below one of similar relevance in the question's language:
# "מתי נוסד SCE?" is answered from the Hebrew history page, not the French one that says the same. When only the
# other language has the answer, it still wins (a weight, not a filter).
LANGUAGE_WEIGHT = 0.85


def language_weight(passage_language: str | None, language: str | None) -> float:
    if not language or not passage_language or passage_language == language:
        return 1.0
    return LANGUAGE_WEIGHT


def readable_title(page_title: str, url: str, heading: str, lang: str = "he") -> str:
    """A source name a visitor understands. PDFs often have file names like "1497431810838": then the
    document is called "מסמך PDF". Page markers become "עמ' 7" (or "p. 7")."""
    title = (page_title or "").strip()
    if not re.search(r"[A-Za-z\u0590-\u05ff]{3,}", title):
        title = ("מסמך PDF" if lang == "he" else "PDF document") if url.lower().split("?")[0].endswith(".pdf") else (title or url)
    last = (heading or "").split(" > ")[-1].strip()
    m = re.fullmatch(r"Page (\d+)", last)
    if m:
        return f"{title}, {'עמ' + chr(39) if lang == 'he' else 'p.'} {m.group(1)}"
    return f"{title} - {last}" if last and last != title else title


@dataclass
class RetrievedChunk:
    chunk: IndexedChunk
    relevance: float
    dense: float
    sparse: float

    @property
    def citation(self) -> dict:
        return {"url": self.chunk.url, "title": readable_title(self.chunk.page_title, self.chunk.url,
                                                               self.chunk.heading, self.chunk.language)[:200]}


class CrossEncoderReranker:
    """Second-stage ranking (e.g. BAAI/bge-reranker-v2-m3, made to pair with bge-m3): reads the question and
    each passage together and orders the candidates again. Runs locally (GPU when there is one)."""

    MAX_CHARS = 1200
    gives_probabilities: bool | None = None  # None: decided by the values (see _probs)

    def __init__(self, model: str):
        from sentence_transformers import CrossEncoder  # optional dependency

        self.name = model
        self.model = CrossEncoder(model, max_length=512)
        self.gives_probabilities = self._applies_sigmoid(self.model)
        log.info("re-ranker %s loaded (%s)", model, "returns probabilities" if self.gives_probabilities
                 else "returns logits, turned into probabilities here")

    @staticmethod
    def _applies_sigmoid(model) -> bool | None:
        """sentence-transformers 3+ already applies a sigmoid to a one-score model (like bge-reranker-v2-m3).
        Applying it again squeezes every score into 0.5-0.73: an unrelated question then scores 0.50 instead
        of ~0.00 and passes any gate (measured on Milgam: "מי זכה במונדיאל 1986?" got 0.500)."""
        for attr in ("activation_fn", "activation_fct", "default_activation_function"):
            fn = getattr(model, attr, None)
            if fn is not None:
                return "sigmoid" in type(fn).__name__.lower()
        return None  # unknown version: decided by the values themselves

    def _probs(self, raw) -> np.ndarray:
        raw = np.asarray(raw, dtype=np.float32).reshape(-1)
        already = self.gives_probabilities
        if already is None:
            already = bool(raw.size) and float(raw.min()) >= 0.0 and float(raw.max()) <= 1.0
        return raw if already else 1 / (1 + np.exp(-raw))

    def scores(self, query: str, items: list[RetrievedChunk]) -> list[float]:
        """The re-ranker's own judgement (0..1) of every item, nothing mixed in."""
        if not items:
            return []
        return [float(p) for p in self._probs(self.model.predict(
            [(query, (it.chunk.heading + "\n" if it.chunk.heading else "") + it.chunk.text[:self.MAX_CHARS])
             for it in items]))]


@lru_cache
def get_reranker() -> CrossEncoderReranker | None:
    name = get_settings().reranker_model
    if not name:
        return None
    try:
        return CrossEncoderReranker(name)
    except Exception as exc:  # noqa: BLE001
        log.warning("Re-ranker %s unavailable (%s); continuing without it", name, exc)
        return None


@dataclass
class Found:
    """What one search found, and whether the site answers it.
    confidence: the re-ranker's probability when it judged (0..1), otherwise the absolute hybrid relevance
    (meaning and word coverage on the site's calibrated scale). The gate depends on which one it is."""
    results: list[RetrievedChunk]
    confidence: float
    judged: bool

    def gate(self, offline: bool = False, loose: bool = False) -> float:
        """loose: one or two words that are not a question ("חדווה"); a stronger match is needed, otherwise the
        bot asks what was meant instead of guessing."""
        st = get_settings()
        if self.judged:
            return st.v2_min_rerank_loose if loose else st.v2_min_rerank
        base = st.min_relevance if offline else st.min_relevance_llm
        return max(base, st.min_relevance_loose) if loose else base

    def answers(self, offline: bool = False, loose: bool = False) -> bool:
        return bool(self.results) and self.confidence >= self.gate(offline, loose)


class Retriever:
    """One search for the whole system (the chat, the offered questions, the dashboard tester, the reports):
    1. every wording of the question is searched by meaning (embeddings) and by words (BM25);
    2. the lists are fused by rank (Reciprocal Rank Fusion: sum of 1 / (60 + rank)), so no score scale has
       to be tuned and a passage found by several wordings rises;
    3. the re-ranker, when installed, reads the question with each candidate and is the single judge: its
       score orders the passages and decides whether the site answers at all.
    The knowledge card is always among the candidates, so the judge can pick it for "who/when/where"."""

    def __init__(self, session: Session, embedder: Embedder | None = None):
        self.session = session
        self.embedder = embedder or get_embedder()

    def retrieve(self, site_id: str, queries, k: int | None = None, **kw) -> list[RetrievedChunk]:
        """The passages only (see search)."""
        return self.search(site_id, queries, k, **kw).results

    def search(self, site_id: str, queries, k: int | None = None, *, judge_query: str = "",
               mode: str = "hybrid", knowledge: str = "kb_first", pdfs: bool = True, learned: bool = True,
               context: bool = True, rerank: bool | None = None, language: str | None = None) -> Found:
        """queries: one text or several wordings of the same question (the visitor's own words first).
        mode: "hybrid" (both lists), "dense" (meaning only) or "sparse" (words only), for the evaluation.
        rerank: None = when a re-ranker is installed, True = required, False = never.
        language: the question's language ("he" / "en"): passages in it are preferred (LANGUAGE_WEIGHT)."""
        st = get_settings()
        k = k or st.retrieval_top_k
        if isinstance(queries, str):
            queries = [queries]
        queries = [q.strip() for q in dict.fromkeys(q for q in queries if q and q.strip())]
        index = index_cache.get(self.session, site_id, self.embedder)
        if len(index) == 0 or not queries:
            return Found([], 0.0, False)
        from app.nlp.slang import extra_terms

        use_ctx = learned and context and index.ctx_matrix is not None
        matrix = index.ctx_matrix if use_ctx else index.matrix
        bm25_index = index.ctx_bm25 if use_ctx else index.bm25
        allowed = np.ones(len(index), dtype=bool)
        if knowledge == "kb":
            allowed &= index.is_kb
        elif knowledge == "site":
            allowed &= ~index.is_kb
        if not pdfs:
            allowed &= ~index.is_pdf
        if not learned:
            allowed &= ~index.is_learned
        if not allowed.any():
            return Found([], 0.0, False)

        depth, rrf_k = st.v2_list_depth, st.v2_rrf_k
        fused = np.zeros(len(index), dtype=np.float64)
        best_dense = np.full(len(index), -np.inf, dtype=np.float32)
        best_sparse = np.zeros(len(index), dtype=np.float32)
        best_bm25 = np.zeros(len(index), dtype=np.float32)
        for q in queries:
            extra = extra_terms(q)
            text = f"{q} {extra}" if extra else q
            dense = np.where(allowed, matrix @ self.embedder.embed_query(text), -np.inf)
            bm = np.where(allowed, np.asarray(bm25_index.scores(text)), 0.0)
            best_dense = np.maximum(best_dense, dense)
            best_bm25 = np.maximum(best_bm25, bm)
            if mode != "sparse":
                for rank, i in enumerate(np.argsort(-dense)[:depth]):
                    if allowed[i]:
                        fused[i] += 1.0 / (rrf_k + rank + 1)
            for rank, i in enumerate(i for i in np.argsort(-bm)[:depth] if bm[i] > 0):
                if mode != "dense":
                    fused[i] += 1.0 / (rrf_k + rank + 1)
                best_sparse[i] = max(best_sparse[i], bm25_index.query_coverage(text, i))
        dense_rel = to_unit_relevance(np.where(np.isfinite(best_dense), best_dense, -1.0), self.embedder, index.scale)
        n = st.v2_rerank_top
        cand = [int(i) for i in np.argsort(-fused)[: n * 2] if fused[i] > 0]
        cand += [i for i in range(len(index)) if allowed[i] and index.chunks[i].topic == "profile" and i not in cand]

        def absolute(i: int) -> float:  # on the 0..1 scale the gate reads; one measure per mode
            if mode == "dense":
                return float(dense_rel[i])
            if mode == "sparse":
                return float(best_sparse[i])
            return float(DENSE_WEIGHT * dense_rel[i] + SPARSE_WEIGHT * best_sparse[i])

        results = [RetrievedChunk(index.chunks[i], absolute(i), float(dense_rel[i]), float(best_sparse[i])) for i in cand]
        order = {id(r.chunk): float(fused[i]) for r, i in zip(results, cand)}
        results.sort(key=lambda r: order[id(r.chunk)], reverse=True)
        if index.has_ai:  # an AI-written question stands for its page: the page's own text is used
            results = self._page_text_for_ai_hits(index, results, best_bm25 if mode == "sparse" else best_dense,
                                                  None if allowed.all() else allowed)
        results = results[:n] + [r for r in results[n:] if r.chunk.topic == "profile"]  # the card is always read

        reranker = get_reranker() if rerank is not False else None
        if rerank and reranker is None:
            raise RuntimeError("no re-ranker available: set RERANKER_MODEL and install sentence-transformers")
        if reranker is not None:
            for r, p in zip(results, reranker.scores(judge_query or queries[0], results)):
                r.relevance = p
            confidence = max((r.relevance for r in results), default=0.0)
        else:
            if mode != "sparse":  # only a shared word is not the same meaning
                results = [r for r in results if r.dense >= st.min_dense_relevance] or results
            confidence = max((r.relevance for r in results
                              if mode == "sparse" or r.dense >= st.min_dense_relevance), default=0.0)

        def priority(r: RetrievedChunk) -> float:  # the bot owner's own answers first, linked PDFs last
            same = language_weight(r.chunk.language, language)  # then the question's language
            if knowledge == "kb_first" and r.chunk.source == "kb":
                return r.relevance * KB_PRIORITY * same
            return r.relevance * (PDF_WEIGHT if r.chunk.is_pdf else 1.0) * same

        results.sort(key=priority, reverse=True)
        return Found(self._diverse(results, k), float(confidence), reranker is not None)

    @staticmethod
    def _page_text_for_ai_hits(index, results, score, allowed):
        """A hit on the AI-written questions of a page stands for that page: it is replaced by the page's
        own best passages, so answers and citations always come from the real text of the site."""
        out, seen = [], set()
        for r in results:
            if r.chunk.origin == "ai":
                own = [j for j in index.page_text.get(r.chunk.page_id, []) if allowed is None or allowed[j]]
                picks = sorted(own, key=lambda j: float(score[j]), reverse=True)[:2]
                subs = [RetrievedChunk(index.chunks[j], r.relevance, r.dense, r.sparse) for j in picks]
            else:
                subs = [r]
            for s in subs:
                if id(s.chunk) not in seen:
                    seen.add(id(s.chunk))
                    out.append(s)
        return out

    @staticmethod
    def _diverse(results, k):
        out, per_url = [], {}
        for r in results:
            if per_url.get(r.chunk.url, 0) >= 2:
                continue
            per_url[r.chunk.url] = per_url.get(r.chunk.url, 0) + 1
            out.append(r)
            if len(out) >= k:
                break
        return out
