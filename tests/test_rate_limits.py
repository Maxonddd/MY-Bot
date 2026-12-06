"""Free-tier rate limits: short waits are retried, a used-up daily quota stops cleanly, repeated texts are cached."""
import httpx
import pytest

from app.knowledge.embeddings import OpenAIEmbedder
from app.llm.ratelimit import QuotaExhausted


def _embedder(handler) -> OpenAIEmbedder:
    e = OpenAIEmbedder("m", "key", "http://fake/v1")
    e._client = httpx.Client(base_url="http://fake/v1/", transport=httpx.MockTransport(handler))
    return e


def _ok(request: httpx.Request) -> httpx.Response:
    import json
    texts = json.loads(request.content)["input"]
    return httpx.Response(200, json={"data": [{"index": i, "embedding": [1.0, float(len(t))]} for i, t in enumerate(texts)]})


def test_short_rate_limit_is_retried():
    calls = {"n": 0}

    def handler(request):
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(429, headers={"retry-after": "0"}, text="slow down")
        return _ok(request)

    vecs = _embedder(handler).embed_documents(["a", "bb"])
    assert vecs.shape == (2, 2) and calls["n"] == 2


def test_daily_quota_raises_clear_error():
    def handler(request):
        return httpx.Response(429, json={"error": {"details": [{"retryDelay": "43000s"}]}})

    with pytest.raises(QuotaExhausted):
        _embedder(handler).embed_documents(["a"])


def test_same_text_requested_once():
    calls = {"n": 0}

    def handler(request):
        calls["n"] += 1
        return _ok(request)

    e = _embedder(handler)
    e.embed_query("כמה שנים לומדים?")
    e.embed_query("כמה שנים לומדים?")
    e.embed_documents(["כמה שנים לומדים?", "אחר"])
    assert calls["n"] == 2


def test_response_without_index_field():
    import json

    def handler(request):
        texts = json.loads(request.content)["input"]
        return httpx.Response(200, json={"data": [{"embedding": [1.0, float(len(t))]} for t in texts]})

    vecs = _embedder(handler).embed_documents(["a", "bbb"])
    assert vecs.shape == (2, 2) and vecs[1][1] > vecs[0][1]


def test_backup_llm_answers_when_main_is_overloaded(monkeypatch):
    import asyncio
    import json

    from app.llm import providers
    from app.llm.prompts import GenerationRequest

    def handler(request):
        if "main" in str(request.url):
            return httpx.Response(503, headers={"retry-after": "0"}, json={"error": {"status": "UNAVAILABLE"}})
        body = "data: " + json.dumps({"choices": [{"delta": {"content": "תשובה מהגיבוי [1]"}}]}) + "\n\ndata: [DONE]\n\n"
        return httpx.Response(200, text=body, headers={"content-type": "text/event-stream"})

    real = httpx.AsyncClient
    monkeypatch.setattr(providers.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    llm = providers.FallbackProvider(
        providers.OpenAIProvider(model="m", base_url="http://main/v1", api_key="k"),
        providers.OpenAIProvider(model="b", base_url="http://backup/v1", api_key="k", reasoning_effort=""),
    )
    req = GenerationRequest(question="q", language="he", site_name="s", passages=[])

    async def run():
        return "".join([t async for t in llm.stream(req)])

    assert asyncio.run(run()) == "תשובה מהגיבוי [1]"


def test_shorter_vectors_take_less_memory_and_change_the_name():
    """EMBEDDING_DIMENSIONS: only the first numbers are kept, normalised again; a new name embeds passages again."""
    import json

    import numpy as np

    def handler(request):
        texts = json.loads(request.content)["input"]
        return httpx.Response(200, json={"data": [{"embedding": [3.0, 4.0, 100.0, 100.0]} for _ in texts]})

    full, short = _embedder(handler), OpenAIEmbedder("m", "key", "http://fake/v1", dimensions=2)
    short._client = full._client
    assert full.name == "openai:m" and short.name == "openai:m@2"
    v = short.embed_documents(["a", "b"])
    assert v.shape == (2, 2) and np.allclose(v[0], [0.6, 0.8])
    assert full.embed_documents(["a"]).shape == (1, 4)
