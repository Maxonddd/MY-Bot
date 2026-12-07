"""Application settings, loaded from environment variables / .env."""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # General
    app_env: str = "development"
    public_base_url: str = "http://localhost:8080"
    database_url: str = "sqlite:///./data/chatbot.db"
    sites_dir: Path = Path("config/sites")
    admin_token: str = "change-me"

    # Models
    llm_provider: str = "offline"  # offline | openai | anthropic
    openai_api_key: str = ""
    openai_model: str = "gpt-4o-mini"
    openai_base_url: str = "https://api.openai.com/v1"
    anthropic_api_key: str = ""
    anthropic_model: str = "claude-haiku-5-5"
    llm_temperature: float = 0.1
    llm_max_tokens: int = 2048
    # Ollama: the context window sent with EVERY request (native /api/chat), so the rules, the passages and the
    # conversation always fit, whatever the model's own default (Ollama's default is only 2048-4096 tokens).
    llm_num_ctx: int = 8192
    # Optional "reasoning_effort" for thinking models (e.g. "low" for Gemini). Empty = not sent.
    llm_reasoning_effort: str = ""
    # Answer length: "short" (one or two sentences, only what was asked) or "normal" (up to ~120 words).
    answer_length: str = "short"
    # Rewrite follow-up questions ("and on Friday?") into standalone search queries with the LLM.
    query_rewriting: bool = True
    sentiment_model: str = ""  # optional, e.g. avichr/heBERT_sentiment_analysis (needs transformers + torch)
    # Send each new ticket and status change to another system (CRM, Zapier/Make/n8n, Slack, Discord, Teams).
    webhook_url: str = ""
    webhook_secret: str = ""
    # Optional backup LLM (any OpenAI-compatible API, e.g. local Ollama) used when the main one fails
    # (overloaded, quota exhausted, no internet). Empty = no backup.
    fallback_llm_base_url: str = ""
    fallback_llm_model: str = ""
    fallback_llm_api_key: str = ""

    embedding_provider: str = "hashing"  # hashing | openai | sentence-transformers
    openai_embedding_model: str = "text-embedding-3-small"
    # Embeddings can use a different OpenAI-compatible service than the LLM (e.g. Groq LLM + Gemini
    # embeddings). Empty = same URL/key as the LLM (OPENAI_BASE_URL / OPENAI_API_KEY).
    embedding_base_url: str = ""
    embedding_api_key: str = ""
    # EMBEDDING_PROVIDER=openai: keep only the first N numbers of each vector (0 = all). For models trained for it
    # (gemini-embedding-001, OpenAI text-embedding-3): 768 takes a quarter of the memory of 3072, with little loss.
    embedding_dimensions: int = 0
    st_embedding_model: str = "intfloat/multilingual-e5-small"
    reranker_model: str = ""

    # Retrieval & guardrails
    retrieval_top_k: int = 5
    min_relevance: float = 0.30          # gate used with the offline (extractive) answerer
    min_relevance_llm: float = 0.25      # gate with a real LLM (relevance is calibrated per embedding model)
    min_dense_relevance: float = 0.15    # the meaning must match too, not only a shared rare word
    # the search: fused lists (RRF), the re-ranker as the single judge
    # re-ranker probability (0..1) from which the site counts as answering. Measured on Milgam with
    # bge-reranker-v2-m3: unrelated questions <= 0.004, real questions about the site >= 0.10.
    v2_min_rerank: float = 0.05
    v2_min_rerank_loose: float = 0.20    # the same for one or two loose words ("חדווה"): ask instead of guessing
    min_relevance_loose: float = 0.45    # without a re-ranker
    v2_min_overlap: float = 0.05         # an answer to a non-site message sharing less than this with the passages is not from the site
    v2_rerank_top: int = 12              # candidates the re-ranker reads (each costs time on a CPU)
    v2_rrf_k: int = 60                   # Reciprocal Rank Fusion constant (the usual value)
    v2_list_depth: int = 50              # passages taken from every list before fusing
    v2_understand_timeout: float = 25.0  # seconds for the understanding step; then the question is used as is
    # word overlap of an answer with its passages below which it is noted in the log (never blocked: the facts
    # are checked exactly)
    min_faithfulness_with_fact_check: float = 0.25
    # Show the answer word by word while it is written. Off: the answer appears once it passed the checks,
    # so a reply is never shown and then replaced by "not found".
    stream_answers: bool = False
    chunk_max_chars: int = 1200
    chunk_overlap_chars: int = 150

    # Hand-over
    max_abstentions_before_handoff: int = 3
    repeat_similarity_threshold: float = 0.85

    # Email
    email_backend: str = "console"  # console | smtp
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_password: str = ""
    smtp_use_tls: bool = True
    email_from: str = "chatbot@example.com"

    # Crawling
    crawler_user_agent: str = "SmartWebsiteChatBot/0.1"
    crawler_delay_seconds: float = 0.5
    # Safety limit only (protects against endless calendars/filters). Sites are crawled completely by default.
    # Pages read in one scan, unless the bot's settings say otherwise (dashboard: "הגדרות הבוט" > סריקה). Big sites
    # (a municipality) can have endless calendars and lists; the pages already read are kept when the limit is hit.
    crawler_max_pages: int = 1500
    crawler_max_pages_limit: int = 50000  # the most a bot's setting may ask for
    crawler_timeout_seconds: float = 15.0

    # API protection
    rate_limit_per_minute: int = 30  # chat messages per address (other widget requests: their own minute limit)
    rate_limit_per_hour: int = 300  # chat messages per address in an hour
    rate_limit_per_conversation: int = 10  # messages in a row: per conversation in a minute
    daily_messages_per_bot: int = 3000  # visitor messages per bot per day (0 = no limit)
    max_concurrent_answers: int = 3  # answers written at the same time; the rest wait in a queue (0 = no queue)
    answer_queue_max: int = 20  # waiting in the queue at most; more get "busy, try again"
    answer_queue_wait_seconds: float = 90.0  # the longest wait in the queue
    max_request_mb: float = 2.0  # largest request body (JSON); uploads to the knowledge base: max_upload_mb
    max_upload_mb: float = 30.0  # a 20 MB file is about 27 MB as base64
    # Who is in front of the server, and so which header holds the visitor's real address:
    #   cloudflare - the share link (cloudflared on this computer): CF-Connecting-IP (the default)
    #   caddy      - Caddy or nginx on this computer: the last address in X-Forwarded-For
    #   none       - nothing: the connection's own address; every forwarding header is ignored
    # Headers count only on a connection from this computer itself (the proxy), so a visitor cannot fake them.
    trusted_proxy: str = "cloudflare"
    # Pages the learning (app/knowledge/enrich.py) works on at the same time. 0 = automatic: 1 with a model on this
    # computer (one graphics card answers one request at a time; visitors come first), 4 with an AI service (API).
    learning_concurrency: int = 0
    # ADMIN_TOKEN signs in only on the server's own computer. 1 = from anywhere (tests only; never on a shared server)
    admin_token_anywhere: bool = False
    # roles that must use two-step sign-in (an authenticator app); others may turn it on in their profile
    mfa_required_roles: str = "admin,manager"


@lru_cache
def get_settings() -> Settings:
    return Settings()
