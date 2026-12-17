"""Application configuration loaded from environment variables and `.env`."""

from functools import lru_cache
from pathlib import Path
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime settings for Hindsight memory, Groq LLM, and the FastAPI server."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # Hindsight memory layer
    hindsight_base_url: str = Field(
        default="http://localhost:8888",
        alias="HINDSIGHT_BASE_URL",
    )
    hindsight_api_key: str = Field(
        default="",
        alias="HINDSIGHT_API_KEY",
    )
    hindsight_bank_id: str = Field(
        default="incident-response-demo",
        alias="HINDSIGHT_BANK_ID",
    )

    # OpenAI-compatible Groq LLM layer
    groq_api_key: str = Field(
        default="",
        alias="GROQ_API_KEY",
    )
    openai_api_key: str = Field(
        default="",
        alias="OPENAI_API_KEY",
    )
    llm_base_url: str = Field(
        default="https://api.groq.com/openai/v1",
        alias="LLM_BASE_URL",
    )
    primary_model: str = Field(
        default="gemini-3.5-flash-lite",
        alias="PRIMARY_MODEL",
    )
    fallback_model: str = Field(
        default="qwen/qwen3-32b",
        alias="FALLBACK_MODEL",
    )
    llm_timeout_seconds: float = Field(
        default=35.0,
        alias="LLM_TIMEOUT_SECONDS",
    )
    llm_max_retries: int = Field(
        default=2,
        alias="LLM_MAX_RETRIES",
    )

    # Server & local timeline replay log
    app_host: str = Field(default="127.0.0.1", alias="APP_HOST")
    app_port: int = Field(default=8000, alias="APP_PORT")
    timeline_log_path: str = Field(
        default="data/timeline_events.json",
        alias="TIMELINE_LOG_PATH",
    )
    seed_file_path: str = Field(
        default="data/incidents_seed.json",
        alias="SEED_FILE_PATH",
    )

    @property
    def resolved_llm_api_key(self) -> str:
        """Prefer GROQ_API_KEY, falling back to OPENAI_API_KEY if supplied."""
        return (self.groq_api_key or self.openai_api_key).strip()

    @property
    def project_root(self) -> Path:
        return Path(__file__).resolve().parent.parent


@lru_cache
def get_settings() -> Settings:
    """Return cached application settings."""
    return Settings()
