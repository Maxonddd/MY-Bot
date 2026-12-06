"""Comparison experiment (ablation study) for the project report.

Part 1 - retrieval methods, on a test set (same format as run_eval.py):
  BM25 only | embeddings only | hybrid | hybrid + re-ranker (when RERANKER_MODEL is set)
  Metrics on answerable questions: hit@1, hit@3, hit@k, MRR@k (the expected page is found, and how high).
  On unanswerable questions (hybrid only, since its relevance is calibrated): share correctly rejected
  by the relevance gate.

Part 2 - follow-up questions (optional, --followups FILE), each line:
  {"history": ["first question", ...], "question": "and on Friday?", "expected_url": "/path"}
  Compared: searching the follow-up as is | joining it to the previous question | rewriting it with
  the LLM from the conversation (needs an LLM_PROVIDER other than offline).

Outputs (in --out, default evaluation/results/<site>-<time>/): results.md (tables for the report),
results.json, details.csv and chart.svg.

Usage:
  python -m evaluation.ablation demo-college evaluation/testset.demo.jsonl \
      --followups evaluation/testset.followups.demo.jsonl
"""
from __future__ import annotations

import argparse
import asyncio
import csv
import json
import sys
import time
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.chat.service import ChatService  # noqa: E402
from app.config import get_settings  # noqa: E402
from app.db.session import get_session, init_db  # noqa: E402
from app.retrieval.retriever import Retriever, get_reranker  # noqa: E402
from app.sites.registry import get_registry  # noqa: E402

CONFIGS = [
    ("bm25", "BM25 בלבד", {"mode": "sparse", "rerank": False}),
    ("dense", "Embeddings בלבד", {"mode": "dense", "rerank": False}),
    ("hybrid", "Hybrid", {"mode": "hybrid", "rerank": False}),
    ("hybrid_rerank", "Hybrid + Re-ranker", {"mode": "hybrid", "rerank": True}),
]


def load(path: str) -> list[dict]:
    return [json.loads(line) for line in Path(path).read_text(encoding="utf-8").splitlines() if line.strip()]


def rank_of(urls: list[str], expected: str | None) -> int | None:
    if not expected:
        return None
    for i, u in enumerate(urls, start=1):
        if u.split("#")[0].endswith(expected):
            return i
    return None


def retrieval_metrics(ranks: list[int | None], k: int) -> dict:
    n = len(ranks) or 1
    return {
        "hit@1": round(100 * sum(1 for r in ranks if r == 1) / n, 1),
        "hit@3": round(100 * sum(1 for r in ranks if r and r <= 3) / n, 1),
        f"hit@{k}": round(100 * sum(1 for r in ranks if r and r <= k) / n, 1),
        "mrr": round(sum(1 / r for r in ranks if r) / n, 3),
    }


def part1(site_id: str, items: list[dict], k: int) -> tuple[list[dict], list[dict]]:
    s = get_settings()
    gate = s.min_relevance if s.llm_provider.lower() == "offline" else s.min_relevance_llm  # same gate as the chat
    have_reranker = get_reranker() is not None
    summary, details = [], []
    session = get_session()
    try:
        retriever = Retriever(session)
        for key, label, opts in CONFIGS:
            if opts["rerank"] and not have_reranker:
                print(f"- {label}: skipped (set RERANKER_MODEL and install sentence-transformers to include it)")
                continue
            ranks, rejected, times = [], [], []
            for it in items:
                t0 = time.perf_counter()
                res = retriever.retrieve(site_id, it["question"], k, **opts)
                times.append((time.perf_counter() - t0) * 1000)
                urls = [r.chunk.url for r in res]
                top = res[0].relevance if res else 0.0
                if it.get("answerable", True):
                    r = rank_of(urls, it.get("expected_url"))
                    ranks.append(r)
                else:
                    rejected.append(top < gate)
                details.append({"config": key, "question": it["question"], "answerable": it.get("answerable", True),
                                "expected_url": it.get("expected_url"), "rank": rank_of(urls, it.get("expected_url")),
                                "top_relevance": round(top, 3), "top_url": urls[0] if urls else ""})
            row = {"config": key, "label": label, **retrieval_metrics(ranks, k),
                   "rejected_unanswerable": (round(100 * sum(rejected) / len(rejected), 1)
                                             if rejected and opts["mode"] == "hybrid" else None),
                   "ms_per_query": round(sum(times) / len(times), 1) if times else None}
            summary.append(row)
            print(f"- {label}: {row}")
    finally:
        session.close()
    return summary, details


async def part2(site_id: str, items: list[dict], k: int) -> list[dict]:
    site = get_registry().get(site_id)
    session = get_session()
    out = []
    try:
        svc = ChatService(session, site)
        retriever = Retriever(session)
        strategies = [("none", "החיפוש כמו שהוא"), ("join", "צירוף לשאלה הקודמת")]
        if not svc.llm.name.startswith("offline"):
            strategies.append(("llm", "הבנת השאלה עם LLM (כמו בצ'אט)"))
        else:
            print("- LLM understanding skipped: LLM_PROVIDER is offline")
        from app.chat import understand

        name = svc._display_name(site.default_language)
        for key, label in strategies:
            ranks = []
            for it in items:
                prev = it.get("history", [])
                if key == "none":
                    q = it["question"]
                elif key == "join":
                    q = f"{prev[-1]} {it['question']}" if prev else it["question"]
                else:  # what the chat searches: the visitor's words and the understood question together
                    u = await understand.understand(svc.llm, it["question"], site_name=name, names=name,
                                                    lang=site.default_language,
                                                    history=[{"role": "user", "content": h} for h in prev])
                    q = u.queries(it["question"])
                res = retriever.retrieve(site_id, q, k)
                ranks.append(rank_of([r.chunk.url for r in res], it.get("expected_url")))
            row = {"config": key, "label": label, **retrieval_metrics(ranks, k)}
            out.append(row)
            print(f"- {label}: {row}")
    finally:
        session.close()
    return out


def table(rows: list[dict], k: int, with_reject: bool) -> str:
    head = ["שיטה", "hit@1", "hit@3", f"hit@{k}", "MRR"] + (["דחייה נכונה של שאלות בלי תשובה", "זמן לשאילתה (ms)"] if with_reject else [])
    lines = ["| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
    for r in rows:
        cells = [r["label"], f"{r['hit@1']}%", f"{r['hit@3']}%", f"{r[f'hit@{k}']}%", str(r["mrr"])]
        if with_reject:
            cells += ["-" if r.get("rejected_unanswerable") is None else f"{r['rejected_unanswerable']}%",
                      str(r.get("ms_per_query", "-"))]
        lines.append("| " + " | ".join(cells) + " |")
    return "\n".join(lines)


def svg_chart(rows: list[dict], k: int, title: str) -> str:
    """Grouped bar chart (hit@1, hit@k, MRR x100) as a self-contained SVG, no plotting library needed."""
    metrics = [("hit@1", "hit@1"), (f"hit@{k}", f"hit@{k}"), ("mrr", "MRR x100")]
    colors = ["#0E7C66", "#2457A6", "#A55F00"]
    w, h, left, bottom, top = 760, 380, 60, 70, 50
    group_w = (w - left - 20) / max(1, len(rows))
    bar_w = min(38, group_w / (len(metrics) + 1))
    plot_h = h - top - bottom
    parts = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" font-family="Arial, sans-serif" font-size="12">',
             f'<rect width="{w}" height="{h}" fill="#fff"/>',
             f'<text x="{w / 2}" y="24" text-anchor="middle" font-size="15" font-weight="bold">{title}</text>']
    for v in range(0, 101, 20):
        y = top + plot_h * (1 - v / 100)
        parts.append(f'<line x1="{left}" x2="{w - 20}" y1="{y:.1f}" y2="{y:.1f}" stroke="#e3e8e6"/>')
        parts.append(f'<text x="{left - 8}" y="{y + 4:.1f}" text-anchor="end" fill="#555">{v}</text>')
    for gi, r in enumerate(rows):
        gx = left + gi * group_w + (group_w - bar_w * len(metrics)) / 2
        for mi, (key, _) in enumerate(metrics):
            val = r[key] * 100 if key == "mrr" else r[key]
            bh = plot_h * val / 100
            x, y = gx + mi * bar_w, top + plot_h - bh
            parts.append(f'<rect x="{x:.1f}" y="{y:.1f}" width="{bar_w - 4:.1f}" height="{bh:.1f}" fill="{colors[mi]}"/>')
            parts.append(f'<text x="{x + (bar_w - 4) / 2:.1f}" y="{y - 4:.1f}" text-anchor="middle" font-size="10">{val:.0f}</text>')
        parts.append(f'<text x="{left + gi * group_w + group_w / 2:.1f}" y="{h - bottom + 20}" text-anchor="middle" direction="rtl">{r["label"]}</text>')
    for mi, (_, name) in enumerate(metrics):
        x = left + mi * 140
        parts.append(f'<rect x="{x}" y="{h - 26}" width="12" height="12" fill="{colors[mi]}"/>')
        parts.append(f'<text x="{x + 18}" y="{h - 16}">{name}</text>')
    parts.append("</svg>")
    return "\n".join(parts)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("site_id")
    ap.add_argument("testset")
    ap.add_argument("--followups", help="JSONL with follow-up questions (part 2)")
    ap.add_argument("--k", type=int, default=5)
    ap.add_argument("--out", help="output folder")
    args = ap.parse_args()

    init_db()
    if get_registry().get(args.site_id) is None:
        raise SystemExit(f"unknown site {args.site_id}")
    out = Path(args.out or f"evaluation/results/{args.site_id}-{datetime.now():%Y%m%d-%H%M}")
    out.mkdir(parents=True, exist_ok=True)
    s = get_settings()

    print("Part 1: retrieval methods")
    p1, details = part1(args.site_id, load(args.testset), args.k)
    p2 = asyncio.run(part2(args.site_id, load(args.followups), args.k)) if args.followups else []

    md = [f"# ניסוי השוואתי: {args.site_id}", "",
          f"- תאריך: {datetime.now():%d/%m/%Y %H:%M}", f"- מודל embeddings: {s.embedding_provider} / {s.openai_embedding_model}",
          f"- מודל שפה: {s.llm_provider} / {s.openai_model}", f"- k = {args.k}", "",
          "## חלק 1: שיטות שליפה", "", table(p1, args.k, True), ""]
    if p2:
        md += ["## חלק 2: שאלות המשך", "", table(p2, args.k, False), ""]
    (out / "results.md").write_text("\n".join(md), encoding="utf-8")
    (out / "results.json").write_text(json.dumps({"retrieval": p1, "followups": p2}, ensure_ascii=False, indent=2), encoding="utf-8")
    with (out / "details.csv").open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(details[0].keys()) if details else ["config"])
        w.writeheader()
        w.writerows(details)
    if p1:
        (out / "chart.svg").write_text(svg_chart(p1, args.k, "Retrieval methods"), encoding="utf-8")
    if p2:
        (out / "chart-followups.svg").write_text(svg_chart(p2, args.k, "Follow-up questions"), encoding="utf-8")
    print(f"\nSaved to {out.resolve()}")
    print("\n".join(md))


if __name__ == "__main__":
    main()
