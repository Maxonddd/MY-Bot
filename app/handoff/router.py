"""Smart routing (spec): choose the department that should receive the ticket by topic.

Score = keyword matches in the conversation + similarity between the conversation and the
department description (+ a bonus when the retrieved pages carry the department's topic).
"""
from __future__ import annotations

import numpy as np

from app.knowledge.embeddings import Embedder, get_embedder
from app.nlp.text import tokenize
from app.sites.schemas import Department, SiteConfig, localize


def route(site: SiteConfig, conversation_text: str, topics: list[str] | None = None,
          embedder: Embedder | None = None) -> Department | None:
    if not site.departments:
        return None
    embedder = embedder or get_embedder()
    conv_tokens = set(tokenize(conversation_text))
    q = embedder.embed_query(conversation_text)
    topics_l = {t.lower() for t in (topics or []) if t}

    best, best_score, any_keyword = None, -1.0, False
    for dep in site.departments:
        kw_hits = sum(1 for kw in dep.keywords if set(tokenize(kw)) & conv_tokens)
        any_keyword = any_keyword or kw_hits > 0
        desc = " ".join([localize(dep.name, "he"), localize(dep.name, "en"), dep.description, " ".join(dep.keywords)])
        sim = float(np.dot(q, embedder.embed_query(desc)))
        topic_bonus = 0.5 if any(t in desc.lower() for t in topics_l) else 0.0
        score = kw_hits + sim + topic_bonus
        if score > best_score:
            best, best_score = dep, score

    # Without any keyword or topic evidence, prefer the configured default department.
    if (not any_keyword and not topics_l or best_score <= 0.15) and site.handoff.default_department:
        return site.department(site.handoff.default_department) or best
    return best
