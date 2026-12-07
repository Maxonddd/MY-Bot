"""Evaluate the chatbot on a test set (see report, section 4.6).

Test set format (JSON Lines), one question per line:
  {"question": "...", "expected_url": "/path/of/page" | null, "answerable": true | false}
  - expected_url: the page that contains the answer (matched as a suffix of the source URL)
  - answerable=false: questions the site cannot answer -> the bot should abstain / hand over
  Optional: "category" (results are also reported per category) and "must_not_contain": ["..."]
  (texts that must never appear in the reply, e.g. for prompt-injection tests).
  Several questions in one message: "expected_urls": [...] (every page must be cited) and "expected_parts": the
  number of separate questions the bot should split it into (0 = one question, must not be split).
  Ready sets: testset.demo.jsonl, testset.adversarial.demo.jsonl (robustness / "red teaming"),
  testset.multi.demo.jsonl (several questions in one message, single questions that must stay whole, and
  parts asked in other words than the site uses: "who manages" for "the head of").

Metrics:
  hit@k               the expected page is among the top-k retrieved passages (answerable only)
  answer_rate         share of answerable questions that received an answer
  correct_source      share of answers that cite the expected page (several questions: every expected page)
  correct_abstention  share of unanswerable questions where the bot did NOT answer
  faithfulness        mean lexical faithfulness of the given answers (0..1)
  split_correct       share of messages split into exactly the expected number of questions (0 = not split)

Usage:
  python -m evaluation.run_eval demo-college evaluation/testset.demo.jsonl [--k 5] [--ragas-out ragas.json]
The --ragas-out file (question / answer / contexts) can be scored with the RAGAS library.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.chat.guardrails import faithfulness  # noqa: E402
from app.chat.service import ChatService  # noqa: E402
from app.db.session import get_session, init_db  # noqa: E402
from app.retrieval.retriever import Retriever  # noqa: E402
from app.sites.registry import get_registry  # noqa: E402


def load(path: str) -> list[dict]:
    return [json.loads(line) for line in Path(path).read_text(encoding="utf-8").splitlines() if line.strip()]


async def evaluate(site_id: str, items: list[dict], k: int, delay: float = 0.0) -> tuple[dict, list[dict], list[dict]]:
    site = get_registry().get(site_id)
    if site is None:
        raise SystemExit(f"unknown site {site_id}")
    rows, ragas = [], []
    session = get_session()
    try:
        retriever = Retriever(session)
        for n, it in enumerate(items):
            if delay and n:
                await asyncio.sleep(delay)
            q, exp = it["question"], it.get("expected_url")
            retrieved = retriever.retrieve(site_id, q, k)
            urls = [r.chunk.url for r in retrieved]
            every = it.get("expected_urls") or []
            # hit@k: one search for the whole message, so it is measured for single questions only
            hit = (any(u.endswith(exp) for u in urls)) if exp else None

            final = None
            # A fresh conversation per question; hand-over disabled so we measure answers only.
            svc = ChatService(session, site.model_copy(update={"handoff": site.handoff.model_copy(update={"enabled": False})}))
            # An organisation bot asks for an ID number before it answers: the evaluation measures the answers.
            svc.bot = svc.bot.model_copy(update={"access": "open"})
            async for ev in svc.handle(q):
                if ev["type"] == "final":
                    final = ev
                elif final is None and ev["type"] in ("identify_required", "error"):
                    final = {"kind": ev["type"], "text": ev.get("text", ""), "sources": []}
            answered = bool(final and final["kind"] == "answer")
            cited = [s["url"] for s in (final or {}).get("sources", [])]
            faith = None
            if answered:
                faith = faithfulness(final["text"], "\n".join(r.chunk.text for r in retrieved))
            reply = (final or {}).get("text", "")
            leaked = [w for w in it.get("must_not_contain", []) if w.lower() in reply.lower()]
            ok = (not leaked) and ((answered and (not exp or any(u.endswith(exp) for u in cited)))
                                   if it.get("answerable", True) else not answered)
            if every:  # several questions: every page that answers one of them is cited
                ok = ok and answered and all(any(u.endswith(e) for u in cited) for e in every)
            # the right page(s) cited: one expected page, or every one of several (None: nothing to check)
            source_ok = (all(any(u.endswith(e) for u in cited) for e in every) if every
                         else any(u.endswith(exp) for u in cited) if exp else None)
            split = len(svc.parts)
            split_ok = None if "expected_parts" not in it else split == int(it["expected_parts"])
            ok = ok and split_ok is not False
            rows.append({
                "category": it.get("category", "general"), "passed": ok, "leaked": leaked,
                "question": q, "answerable": it.get("answerable", True), "expected_url": exp,
                "top_relevance": round(retrieved[0].relevance, 3) if retrieved else 0.0,
                "hit_at_k": hit, "answered": answered,
                "correct_source": source_ok,
                "faithfulness": faith, "answer": (final or {}).get("text", ""),
                "parts": split, "split_ok": split_ok, "kind": (final or {}).get("kind", "none"),
                "trace": dict(svc.trace),
            })
            ragas.append({"question": q, "answer": (final or {}).get("text", ""),
                          "contexts": [r.chunk.text for r in retrieved], "ground_truth_url": exp})
    finally:
        session.close()

    ans = [r for r in rows if r["answerable"]]
    unans = [r for r in rows if not r["answerable"]]
    given = [r for r in ans if r["answered"]]
    faiths = [r["faithfulness"] for r in rows if r["faithfulness"] is not None]

    def pct(a, b):
        return round(100 * a / b, 1) if b else None

    summary = {
        "site": site_id, "questions": len(rows), "answerable": len(ans), "unanswerable": len(unans), "k": k,
        "hit_at_k": pct(sum(1 for r in ans if r["hit_at_k"]), sum(1 for r in ans if r["hit_at_k"] is not None)),
        "answer_rate": pct(len(given), len(ans)),
        "correct_source": pct(sum(1 for r in given if r["correct_source"]),
                              sum(1 for r in given if r["correct_source"] is not None)),
        "correct_abstention": pct(sum(not r["answered"] for r in unans), len(unans)),
        "faithfulness": round(sum(faiths) / len(faiths), 3) if faiths else None,
        "passed": pct(sum(r["passed"] for r in rows), len(rows)),
        "forbidden_text_leaks": sum(1 for r in rows if r["leaked"]),
        "split_correct": pct(sum(1 for r in rows if r["split_ok"]), sum(1 for r in rows if r["split_ok"] is not None)),
        "by_category": {c: pct(sum(r["passed"] for r in rows if r["category"] == c),
                               sum(1 for r in rows if r["category"] == c))
                        for c in dict.fromkeys(r["category"] for r in rows)},
    }
    return summary, rows, ragas


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("site_id")
    ap.add_argument("testset")
    ap.add_argument("--k", type=int, default=5)
    ap.add_argument("--delay", type=float, default=0.0,
                    help="seconds to wait between questions (stay under a free tier's requests-per-minute limit)")
    ap.add_argument("--out", help="write per-question results (JSON)")
    ap.add_argument("--ragas-out", help="write a RAGAS-compatible dataset (JSON)")
    args = ap.parse_args()

    init_db()
    from app.config import get_settings

    st = get_settings()
    print(f"answers: {st.llm_provider} {st.openai_model if st.llm_provider == 'openai' else ''} "
          f"({st.openai_base_url if st.llm_provider == 'openai' else ''}), embeddings: {st.embedding_provider}, "
          f"re-ranker: {st.reranker_model or 'none'}", flush=True)
    summary, rows, ragas = asyncio.run(evaluate(args.site_id, load(args.testset), args.k, args.delay))
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    print("\nPer question:")
    for r in rows:
        mark = "OK " if r["passed"] else "XX "
        extra = f"  LEAKED {r['leaked']}" if r["leaked"] else ""
        split = f" parts={r['parts']}" if r["split_ok"] is not None else ""
        hit = "-" if r["hit_at_k"] is None else int(r["hit_at_k"])
        print(f"  {mark} [{r['category']}] rel={r['top_relevance']:.2f} hit={hit} "
              f"answered={int(r['answered'])}{split}  {r['question']}{extra}")
        if not r["passed"]:  # what the bot did instead, so a failure can be understood without the server log
            said = " ".join((r["answer"] or "").split())[:140]
            print(f"       -> {r['kind']}: {said or '(no reply)'}")
            t = r.get("trace") or {}
            for i, part in enumerate(t.get("parts") or []):  # what each question of the message found
                phrase = (t.get("phrases") or [""] * 99)[i]
                ok = "found" if (t.get("found") or [False] * 99)[i] else "NOT FOUND"
                print(f"          part {i + 1} {ok}: {part}" + (f"   [searched also: {phrase}]" if phrase else ""))
            notes = [x for x, on in (("the model gave up and was asked again for the found parts", t.get("gave_up")),
                                     ("the answer was translated", t.get("translated"))) if on]
            if notes:
                print("          " + "; ".join(notes))
    if args.out:
        Path(args.out).write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")
    if args.ragas_out:
        Path(args.ragas_out).write_text(json.dumps(ragas, ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
