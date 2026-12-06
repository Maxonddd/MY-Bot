"""Okapi BM25 keyword ranking (Robertson & Zaragoza, 2009), with Hebrew-aware tokens."""
from __future__ import annotations

import math
from collections import Counter

from app.nlp.text import tokenize


class BM25:
    def __init__(self, documents: list[str], k1: float = 1.5, b: float = 0.75):
        self.k1, self.b = k1, b
        self.docs = [Counter(tokenize(d)) for d in documents]
        self.lengths = [sum(c.values()) for c in self.docs]
        self.avgdl = (sum(self.lengths) / len(self.lengths)) if self.lengths else 0.0
        df: Counter[str] = Counter()
        for c in self.docs:
            df.update(c.keys())
        n = len(self.docs)
        self.df = dict(df)
        self.idf = {t: math.log(1 + (n - f + 0.5) / (f + 0.5)) for t, f in df.items()}
        # A word that never appears on the site is strong evidence the site does not cover it.
        self.unseen_idf = math.log(1 + (n + 0.5) / 0.5) if n else 1.0

    def scores(self, query: str) -> list[float]:
        q = list(dict.fromkeys(tokenize(query)))
        out = []
        for doc, dl in zip(self.docs, self.lengths):
            s = 0.0
            for t in q:
                tf = doc.get(t)
                if not tf:
                    continue
                denom = tf + self.k1 * (1 - self.b + self.b * dl / (self.avgdl or 1))
                s += self.idf.get(t, 0.0) * tf * (self.k1 + 1) / denom
            out.append(s)
        return out

    def query_coverage(self, query: str, index: int) -> float:
        """Share of query terms (by IDF weight) that appear in document `index` (0..1)."""
        q = list(dict.fromkeys(tokenize(query, expand=False)))
        if not q:
            return 0.0
        doc = self.docs[index]
        total = hit = 0.0
        for t in q:
            variants = tokenize(t)
            w = max((self.idf.get(v, 0.0) for v in variants), default=0.0) or self.unseen_idf
            total += w
            if any(v in doc for v in variants):
                hit += w
        return hit / total if total else 0.0
