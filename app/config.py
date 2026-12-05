"""Centralized environment-driven configuration for ScrumMaster Agent."""

from functools import lru_cache
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    gemini_api_key: str = ""
    mcp_token: str = ""
    argon_model: str = "gemini-4-carbon"
    # Faster model for latency-sensitive paths (chat, digest, quick Ask). Falls back to argon_model on error.
    fast_model: str = "gemini-4-hydrogen"
    decision_model: str = "gemini-decision-1"
    live_model: str = "gemini-3.8-live"
    embedding_model: str = "gemini-embedding-001"
    tts_model: str = "gemini-3.8-flash-tts"
    store_backend: str = "memory"
    snapshot_path: str = "data/snapshot.json"
    port: int = 8080
    app_env: str = "production"


@lru_cache
def get_settings() -> Settings:
    return Settings()
