"""The result re-ranker: orders the candidates again, and the learning report shows its effect."""

from app.retrieval import retriever as R


def test_reranker_orders_the_passages_and_decides(site, ingested, monkeypatch):
    """The re-ranker reads the question with each candidate: its score orders them and is the confidence."""
    from app.db.session import get_session

    class Judge:
        name = "fake"

        def scores(self, query, items):
            return [0.9 if "library" in it.chunk.url else 0.001 for it in items]

    monkeypatch.setattr(R, "get_reranker", lambda: Judge())
    with get_session() as s:
        found = R.Retriever(s).search(site.id, "מתי אפשר לבוא ללמוד בשקט?")
    assert found.judged and "library" in found.results[0].chunk.url and found.confidence == 0.9


def test_report_has_a_reranker_column(monkeypatch, site, ingested):
    import asyncio

    from app.knowledge import report

    fake = type("RR", (), {"name": "fake-reranker", "scores": lambda self, q, it: [0.5 for _ in it]})()
    monkeypatch.setattr(R, "get_reranker", lambda: fake)

    class LLM:
        name = "offline-test"

        async def complete(self, system, user):
            return "[]"

    data = asyncio.run(report.run_report(site, LLM(), lambda s: R.Retriever(s)))
    assert "ranked" in data["overall"] and data["reranker"] == "fake-reranker"
    assert all("ranked" in g for g in data["groups"])
