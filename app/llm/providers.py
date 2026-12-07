"""LLM providers with a common streaming interface.

* OfflineProvider   - no API key; builds an extractive answer from the best-matching sentences.
                      Used for development, tests and demos without internet access.
* OpenAIProvider    - OpenAI-compatible Chat Completions API (also works with Azure/OpenRouter-style
                      endpoints through OPENAI_BASE_URL).
* AnthropicProvider - Anthropic Messages API.
"""
from __future__ import annotations

import asyncio
import json
import logging
from functools import lru_cache
from typing import AsyncIterator, Protocol

import httpx

from app.config import get_settings
from app.llm.ratelimit import RETRY_STATUS, QuotaExhausted, quota_message, retry_delay
from app.llm.prompts import NO_ANSWER, GenerationRequest, build_messages
from app.nlp.text import garble_score, short_units, tokenize

log = logging.getLogger(__name__)


class LLMProvider(Protocol):
    name: str

    def stream(self, req: GenerationRequest) -> AsyncIterator[str]: ...

    async def complete(self, system: str, user: str) -> str: ...


async def _iter_sse(resp: httpx.Response) -> AsyncIterator[dict]:
    async for line in resp.aiter_lines():
        if not line.startswith("data:"):
            continue
        data = line[5:].strip()
        if not data or data == "[DONE]":
            continue
        try:
            yield json.loads(data)
        except json.JSONDecodeError:
            continue


def s_timeout() -> httpx.Timeout:
    # Generous read timeout: a local model (Ollama) may need a while to load into the GPU on first use.
    # Connecting may take long while the machine is busy (a local model loading, the re-ranker on the CPU).
    return httpx.Timeout(connect=30, read=180, write=30, pool=30)


CONNECT_RETRIES = 2  # extra tries when the connection itself fails (the request was never sent)
_CONNECT_ERRORS = (httpx.ConnectTimeout, httpx.ConnectError)


class _ThinkFilter:
    """Removes <think>...</think> blocks that some local models (e.g. Qwen3, DeepSeek-R1 via Ollama)
    put in the answer text, also when the tags are split across streamed chunks."""

    OPEN, CLOSE = "<think>", "</think>"

    def __init__(self):
        self.buf, self.inside = "", False

    def feed(self, chunk: str) -> str:
        self.buf += chunk
        out = []
        while self.buf:
            tag = self.CLOSE if self.inside else self.OPEN
            i = self.buf.find(tag)
            if i >= 0:
                if not self.inside:
                    out.append(self.buf[:i])
                self.buf, self.inside = self.buf[i + len(tag):], not self.inside
                continue
            keep = 0  # hold back a possible partial tag at the end
            for k in range(min(len(tag) - 1, len(self.buf)), 0, -1):
                if tag.startswith(self.buf[-k:]):
                    keep = k
                    break
            if not self.inside:
                out.append(self.buf[:len(self.buf) - keep])
            self.buf = self.buf[len(self.buf) - keep:] if keep else ""
            break
        return "".join(out)

    def flush(self) -> str:
        rest, self.buf = ("" if self.inside else self.buf), ""
        return rest


def strip_think(text: str) -> str:
    f = _ThinkFilter()
    return (f.feed((text or "").replace("\ufffd", "")) + f.flush()).strip()


class OpenAIProvider:
    def __init__(self, model: str | None = None, base_url: str | None = None, api_key: str | None = None,
                 reasoning_effort: str | None = None):
        s = get_settings()
        api_key = api_key if api_key is not None else s.openai_api_key
        if not api_key:
            raise RuntimeError("OPENAI_API_KEY is required for LLM_PROVIDER=openai")
        self.model = model or s.openai_model
        self.name = f"openai:{self.model}"
        self.base_url = (base_url or s.openai_base_url).rstrip("/")
        self.headers = {"Authorization": f"Bearer {api_key}"}
        self.temperature, self.max_tokens = s.llm_temperature, s.llm_max_tokens
        self.reasoning_effort = (s.llm_reasoning_effort if reasoning_effort is None else reasoning_effort).strip()

    @property
    def ollama_root(self) -> str | None:
        """http://localhost:11434 when this is Ollama's OpenAI-compatible address (…:11434/v1). Then the native
        /api/chat is used: only it takes options such as num_ctx with every request."""
        if self.base_url.endswith("/v1") and (":11434" in self.base_url or "ollama" in self.base_url.lower()):
            return self.base_url[: -len("/v1")]
        return None

    def _ollama_body(self, messages: list[dict], stream: bool, temperature: float) -> dict:
        return {"model": self.model, "stream": stream, "messages": messages,
                "options": {"num_ctx": get_settings().llm_num_ctx, "temperature": temperature,
                            "num_predict": self.max_tokens}}

    async def _ollama_stream(self, messages: list[dict]) -> AsyncIterator[str]:
        think = _ThinkFilter()
        sent_any = False
        for attempt in range(CONNECT_RETRIES + 1):
            try:
                async with httpx.AsyncClient(timeout=s_timeout()) as client:
                    async with client.stream("POST", f"{self.ollama_root}/api/chat",
                                             json=self._ollama_body(messages, True, self.temperature)) as resp:
                        if resp.status_code >= 400:
                            detail = (await resp.aread()).decode("utf-8", "replace")[:500]
                            raise RuntimeError(f"Ollama error {resp.status_code}: {detail}")
                        async for line in resp.aiter_lines():
                            if not line.strip():
                                continue
                            try:
                                ev = json.loads(line)
                            except ValueError:
                                continue
                            if ev.get("error"):
                                raise RuntimeError(f"Ollama error: {ev['error']}")
                            # A Hebrew letter split between two tokens can come out of the model as "\ufffd" (a black
                            # question mark in the middle of a word): never shown.
                            delta = ((ev.get("message") or {}).get("content") or "").replace("\ufffd", "")
                            if delta:
                                text = think.feed(delta)
                                if text:
                                    sent_any = True
                                    yield text
                            if ev.get("done"):
                                break
                break
            except _CONNECT_ERRORS as exc:
                if sent_any or attempt == CONNECT_RETRIES:  # never repeat an answer that already started
                    raise
                log.warning("Ollama connection failed (%s), trying again in 1s", type(exc).__name__)
                await asyncio.sleep(1)
        tail = think.flush()
        if tail:
            yield tail

    async def stream(self, req: GenerationRequest) -> AsyncIterator[str]:
        system, msgs = build_messages(req, get_settings().answer_length)
        if self.ollama_root:
            async for text in self._ollama_stream([{"role": "system", "content": system}, *msgs]):
                yield text
            return
        body = {"model": self.model, "stream": True, "temperature": self.temperature,
                "max_tokens": self.max_tokens, "messages": [{"role": "system", "content": system}, *msgs]}
        if self.reasoning_effort:
            body["reasoning_effort"] = self.reasoning_effort
        async with httpx.AsyncClient(timeout=s_timeout()) as client:
            for attempt in range(3):
                async with client.stream("POST", f"{self.base_url}/chat/completions", json=body,
                                         headers=self.headers) as resp:
                    if resp.status_code in RETRY_STATUS:
                        await resp.aread()
                        wait = retry_delay(resp, attempt)
                        if attempt < 2 and wait <= 20:
                            log.warning("LLM API busy (HTTP %s), retrying in %.0fs", resp.status_code, wait)
                            await asyncio.sleep(wait)
                            continue
                        raise QuotaExhausted(quota_message("LLM API", resp))
                    if resp.status_code >= 400:
                        detail = (await resp.aread()).decode("utf-8", "replace")[:500]
                        raise RuntimeError(f"LLM API error {resp.status_code}: {detail}")
                    async for text in self._read_stream(resp):
                        yield text
                    return

    @staticmethod
    async def _read_stream(resp: httpx.Response) -> AsyncIterator[str]:
        think = _ThinkFilter()
        async for ev in _iter_sse(resp):
            for choice in ev.get("choices", []):
                delta = ((choice.get("delta") or {}).get("content") or "").replace("\ufffd", "")
                if delta:
                    text = think.feed(delta)
                    if text:
                        yield text
        tail = think.flush()
        if tail:
            yield tail

    async def complete(self, system: str, user: str) -> str:
        if self.ollama_root:
            messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
            for attempt in range(CONNECT_RETRIES + 1):
                try:
                    async with httpx.AsyncClient(timeout=s_timeout()) as client:
                        resp = await client.post(f"{self.ollama_root}/api/chat",
                                                 json=self._ollama_body(messages, False, 0))
                    break
                except _CONNECT_ERRORS as exc:
                    if attempt == CONNECT_RETRIES:
                        raise
                    log.warning("Ollama connection failed (%s), trying again in 1s", type(exc).__name__)
                    await asyncio.sleep(1)
            if resp.status_code >= 400:
                raise RuntimeError(f"Ollama error {resp.status_code}: {resp.text[:500]}")
            return strip_think((resp.json().get("message") or {}).get("content") or "")
        body = {"model": self.model, "temperature": 0, "max_tokens": self.max_tokens,
                "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]}
        if self.reasoning_effort:
            body["reasoning_effort"] = self.reasoning_effort
        async with httpx.AsyncClient(timeout=s_timeout()) as client:
            for attempt in range(3):
                resp = await client.post(f"{self.base_url}/chat/completions", json=body, headers=self.headers)
                if resp.status_code not in RETRY_STATUS:
                    break
                wait = retry_delay(resp, attempt)
                if attempt == 2 or wait > 20:
                    raise QuotaExhausted(quota_message("LLM API", resp))
                await asyncio.sleep(wait)
            if resp.status_code >= 400:
                raise RuntimeError(f"LLM API error {resp.status_code}: {resp.text[:500]}")
            return strip_think(resp.json()["choices"][0]["message"].get("content") or "")


class AnthropicProvider:
    URL = "https://api.anthropic.com/v1/messages"

    def __init__(self):
        s = get_settings()
        if not s.anthropic_api_key:
            raise RuntimeError("ANTHROPIC_API_KEY is required for LLM_PROVIDER=anthropic")
        self.name = f"anthropic:{s.anthropic_model}"
        self.model = s.anthropic_model
        self.headers = {"x-api-key": s.anthropic_api_key, "anthropic-version": "2023-06-01"}
        self.temperature, self.max_tokens = s.llm_temperature, s.llm_max_tokens

    async def stream(self, req: GenerationRequest) -> AsyncIterator[str]:
        system, msgs = build_messages(req, get_settings().answer_length)
        body = {"model": self.model, "system": system, "messages": msgs, "stream": True,
                "max_tokens": self.max_tokens, "temperature": self.temperature}
        async with httpx.AsyncClient(timeout=s_timeout()) as client:
            async with client.stream("POST", self.URL, json=body, headers=self.headers) as resp:
                resp.raise_for_status()
                async for ev in _iter_sse(resp):
                    if ev.get("type") == "content_block_delta":
                        text = (ev.get("delta") or {}).get("text")
                        if text:
                            yield text

    async def complete(self, system: str, user: str) -> str:
        body = {"model": self.model, "system": system, "max_tokens": 300, "temperature": 0,
                "messages": [{"role": "user", "content": user}]}
        async with httpx.AsyncClient(timeout=s_timeout()) as client:
            resp = await client.post(self.URL, json=body, headers=self.headers)
            resp.raise_for_status()
            return "".join(b.get("text", "") for b in resp.json().get("content", [])).replace("\ufffd", "").strip()


class OfflineProvider:
    """Extractive answers: the best-matching sentences of the retrieved passages, with citations."""

    name = "offline-extractive"
    MIN_OVERLAP = 0.6  # share of the question's content words that must appear in the sentence

    def _best(self, question: str, passages) -> list[tuple[str, int]]:
        """The one or two sentences that answer the question best, with their passage numbers ([] = none)."""
        words = [set(tokenize(w)) for w in tokenize(question, expand=False)]
        scored = []
        for p in passages:
            title_tokens = set(tokenize(p.title))
            for i, sent in enumerate(short_units(p.text)):
                if len(sent) < 15 or garble_score(sent) > 0.12:
                    continue  # too short, or scrambled text from a PDF
                sent_tokens = set(tokenize(sent))
                # A question word counts if it appears in the sentence or in the page/section title.
                in_sentence = sum(1 for w in words if w & sent_tokens)
                hit = sum(1 for w in words if w & (sent_tokens | title_tokens))
                overlap = (hit / len(words)) if words and in_sentence else 0.0
                scored.append((overlap, in_sentence, -p.n, -i, sent, p.n))
        scored.sort(reverse=True)
        if not scored or scored[0][0] < self.MIN_OVERLAP:
            return []
        best = scored[0][0]
        return [(s[4], s[5]) for s in scored if s[0] >= max(self.MIN_OVERLAP, best * 0.8)][:2]

    async def stream(self, req: GenerationRequest) -> AsyncIterator[str]:
        if req.parts:  # several questions: a bullet for each, and a plain "not on the site" for one without an answer
            lines, found = [], False
            for part in req.parts:
                picked = self._best(part, req.passages)[:1]
                found = found or bool(picked)
                if picked:
                    lines.append(f"- {picked[0][0]} [{picked[0][1]}]")
                else:
                    lines.append(f"- {part}: " + ("לא מצאתי על זה מידע באתר." if req.language == "he"
                                                  else "this is not on the website."))
            yield "\n".join(lines) if found else NO_ANSWER
            return
        picked = self._best(req.question, req.passages)
        if not picked:
            yield NO_ANSWER
            return
        for k, (sent, n) in enumerate(picked):
            yield ("" if k == 0 else " ") + f"{sent} [{n}]"

    async def complete(self, system: str, user: str) -> str:
        return ""


class FallbackProvider:
    """Uses the main LLM and switches to the backup one when the main one fails before answering
    (overloaded, quota exhausted, no internet). The answer still goes through the same guardrails."""

    def __init__(self, primary: LLMProvider, backup: LLMProvider):
        self.primary, self.backup = primary, backup
        self.name = primary.name

    async def stream(self, req: GenerationRequest) -> AsyncIterator[str]:
        started = False
        try:
            async for text in self.primary.stream(req):
                started = True
                yield text
            return
        except Exception as exc:  # noqa: BLE001
            if started:
                raise
            log.warning("main LLM failed (%s); answering with backup %s", str(exc)[:160], self.backup.name)
        async for text in self.backup.stream(req):
            yield text

    async def complete(self, system: str, user: str) -> str:
        try:
            return await self.primary.complete(system, user)
        except Exception as exc:  # noqa: BLE001
            log.warning("main LLM failed (%s); using backup %s", str(exc)[:160], self.backup.name)
            return await self.backup.complete(system, user)


def get_backup_llm() -> LLMProvider | None:
    s = get_settings()
    if not (s.fallback_llm_base_url and s.fallback_llm_model):
        return None
    return OpenAIProvider(model=s.fallback_llm_model, base_url=s.fallback_llm_base_url,
                          api_key=s.fallback_llm_api_key or "none", reasoning_effort="")


@lru_cache
def get_llm() -> LLMProvider:
    provider = get_settings().llm_provider.lower()
    if provider == "openai":
        main: LLMProvider = OpenAIProvider()
    elif provider == "anthropic":
        main = AnthropicProvider()
    else:
        if provider != "offline":
            log.warning("Unknown LLM_PROVIDER=%s, using offline", provider)
        return OfflineProvider()
    backup = get_backup_llm()
    return FallbackProvider(main, backup) if backup else main
