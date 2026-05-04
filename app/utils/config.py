"""Centralised application configuration via pydantic-settings.

All values have sensible defaults for local development and can be
overridden by:
  1. A .env file in the project root (auto-loaded by pydantic-settings).
  2. Environment variables (take precedence over .env).

The singleton `settings` object is imported by services and routers.
Using a single object (rather than os.getenv() scattered across the codebase)
makes it easy to override settings in tests without patching the environment.

Example .env:
    GROQ_API_TOKEN=gsk_...
    REDIS_HOST=localhost
    REDIS_PORT=6379
    INDEXES_DIR=data/indexes
    ADMIN_TOKEN=mysecrettoken
    CHAT_HISTORY_LIMIT=20
    CHAT_HISTORY_TTL=86400
"""
from pydantic_settings import BaseSettings


class Settings(BaseSettings):

    # ── Redis ────────────────────────────────────────────────────────────
    redis_host: str = "localhost"
    redis_port: int = 6379

    # ── LLM / AI ────────────────────────────────────────────────────────
    groq_api_token: str | None = None
    # The Groq API token. Required at runtime — the app will log an error
    # and /ask will return 503 if this is not set.

    # ── RAG ──────────────────────────────────────────────────────────────
    indexes_dir: str = "data/indexes"
    # Root directory where per-repo FAISS indexes are persisted.
    # Each repo gets a sub-directory: data/indexes/{repo_name}/
    # This directory is created automatically on first run.

    # ── Chat memory ──────────────────────────────────────────────────────
    chat_history_limit: int = 20
    # Maximum number of messages stored per user in Redis.
    # Older messages are dropped when the limit is reached (LTRIM).
    # Higher values give the LLM more conversational context but increase
    # token usage per request.

    chat_history_ttl: int = 86400
    # Seconds before an idle conversation is automatically evicted from Redis.
    # Default: 86400 = 24 hours. Set to 0 to disable expiry.

    # ── Admin ────────────────────────────────────────────────────────────
    admin_token: str | None = None
    # Bearer token required to call POST /repos.
    # If unset, the endpoint is open (suitable for local dev only).
    # Always set this in shared or production environments.

    class Config:
        env_file = ".env"
        # Ignore unknown fields in .env — old variables left over from a
        # previous version of the app will not cause a startup error.
        extra = "ignore"


# Module-level singleton — import this everywhere instead of instantiating
# Settings() multiple times (each instantiation reads the file again).
settings = Settings()
