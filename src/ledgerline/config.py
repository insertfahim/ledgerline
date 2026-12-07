"""Runtime configuration, loaded from ``LEDGERLINE_*`` environment variables."""

from __future__ import annotations

from functools import lru_cache

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="LEDGERLINE_", env_file=".env", extra="ignore")

    database_url: str = "postgresql+asyncpg://ledgerline:ledgerline@localhost:5432/ledgerline"
    redis_url: str = "redis://localhost:6379/0"

    db_pool_size: int = Field(default=20, ge=1)
    db_max_overflow: int = Field(default=10, ge=0)
    db_lock_timeout_ms: int = Field(default=5_000, ge=0)
    db_statement_timeout_ms: int = Field(default=15_000, ge=0)
    max_transaction_retries: int = Field(default=3, ge=0)

    log_level: str = "INFO"
    log_json: bool = True

    outbox_stream: str = "ledgerline.events"
    outbox_stream_maxlen: int = Field(default=1_000_000, ge=1)
    outbox_batch_size: int = Field(default=200, ge=1)
    outbox_poll_interval_s: float = Field(default=0.25, gt=0)

    hold_sweep_interval_s: float = Field(default=5.0, gt=0)
    reconcile_interval_s: float = Field(default=60.0, gt=0)
    idempotency_retention_hours: int = Field(default=24, ge=1)
    maintenance_interval_s: float = Field(default=3_600.0, gt=0)
    worker_metrics_port: int = Field(default=9100, ge=0, le=65535)

    @field_validator("database_url")
    @classmethod
    def _use_asyncpg_driver(cls, url: str) -> str:
        """Accept the plain ``postgres://`` / ``postgresql://`` URLs hosting providers hand out."""
        for prefix in ("postgres://", "postgresql://"):
            if url.startswith(prefix):
                return "postgresql+asyncpg://" + url.removeprefix(prefix)
        return url


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
