"""Centralised, environment-driven settings."""

from __future__ import annotations

from pathlib import Path

from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict

from shared.paths import REPO_ROOT

# Anchor .env to the repository root (this file lives at <root>/shared/config.py),
# so servers always load the project's credentials regardless of the process CWD
# (e.g. when spawned by an editor with a different working directory).
_PROJECT_ROOT = Path(__file__).resolve().parents[1]


class Settings(BaseSettings):
    """All runtime settings are loaded from environment / .env.

    Never put real secrets in code; use the `.env` file (gitignored).
    """

    model_config = SettingsConfigDict(
        env_file=str(_PROJECT_ROOT / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # Core
    mcp_root: Path = REPO_ROOT
    log_level: str = "INFO"
    allowed_directories: list[str] = [str(REPO_ROOT), "/home/aseps/Workspace", "/tmp"]
    max_file_size_mb: int = 10

    # PostgreSQL + pgvector
    db_url: str = ""
    db_pool_min: int = 1
    db_pool_max: int = 10

    # Redis
    redis_url: str = "redis://localhost:6379/0"

    # Ollama
    ollama_url: str = "http://localhost:11434"
    ollama_embedding_model: str = "nomic-embed-text"
    ollama_embedding_dimension: int = 768
    ollama_chat_model: str = "llama3.2"

    # Rust filesystem bridge
    rust_fs_binary: Path = REPO_ROOT / "bin" / "rust-mcp-filesystem"

    # Optional integrations
    gmail_credentials_path: Path | None = None
    gmail_token_path: Path | None = None
    # Accept both the new GOOGLE_VISION_CREDENTIALS_PATH and the legacy
    # GOOGLE_VISION_KEY_PATH names (both are service-account JSON).
    google_vision_credentials_path: Path | None = Field(
        default=None,
        validation_alias=AliasChoices("GOOGLE_VISION_CREDENTIALS_PATH", "GOOGLE_VISION_KEY_PATH"),
    )
    gemini_api_key: str | None = None
    telegram_bot_token: str | None = None
    telegram_chat_id: str | None = None
    openai_api_key: str | None = None
    anthropic_api_key: str | None = None

    # MikroTik RouterOS (REST API + SSH)
    mikrotik_host: str | None = None
    mikrotik_port: int = 443  # REST API port (www-ssl service on RouterOS v7)
    mikrotik_scheme: str = "https"
    mikrotik_user: str | None = None
    mikrotik_password: str | None = None
    mikrotik_tls_verify: bool = False  # self-signed certs are common on RouterOS
    mikrotik_ssh_port: int = 22

    # MikroTik RouterOS 2 (REST API + SSH)
    mikrotik2_host: str | None = None
    mikrotik2_port: int = 443
    mikrotik2_scheme: str = "https"
    mikrotik2_user: str | None = None
    mikrotik2_password: str | None = None
    mikrotik2_tls_verify: bool = False
    mikrotik2_ssh_port: int = 22

    # RunPod Serverless GPU (RUNPOD_* env / config/env/.env.cloud)
    runpod_api_key: str | None = None
    runpod_endpoint_id: str | None = None
    runpod_ocr_endpoint_id: str | None = None
    runpod_heavy_ocr_endpoint_id: str | None = None
    runpod_heavy_ocr_api_key: str | None = None
    runpod_api_key_surya_ocr: str | None = None

    # SQLite memory & knowledge (local-first default)
    memory_db_path: Path = REPO_ROOT / "data" / "memory_v2.db"
    knowledge_db_path: Path = REPO_ROOT / "data" / "knowledge_v2.db"

    # Workspace knowledge
    workspace_root: Path = Path("/home/aseps/Workspace")
    knowledge_max_files_per_run: int = 200


_settings: Settings | None = None


def get_settings() -> Settings:
    global _settings
    if _settings is None:
        _settings = Settings()
    return _settings
