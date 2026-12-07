"""Configuração da aplicação via variáveis de ambiente (pydantic-settings)."""

from __future__ import annotations

from datetime import datetime
from functools import lru_cache
from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo

from pydantic import AliasChoices, Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

DEFAULT_TIMEZONE = "America/Sao_Paulo"
TZ_SP = ZoneInfo(DEFAULT_TIMEZONE)


def now_sp() -> datetime:
    """Retorna o datetime atual no fuso explícito America/Sao_Paulo."""
    return datetime.now(TZ_SP)


class Settings(BaseSettings):
    """Configurações carregadas de variáveis de ambiente / arquivo .env."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # Runtime & Timezone
    app_env: str = "development"
    tz: str = DEFAULT_TIMEZONE

    # Diretórios de dados (fora do versionamento Git em uso real)
    vault_dir: Path = Path("./vault")
    data_dir: Path = Path("./data")

    # LLM (Google Gemini API)
    gemini_api_key: SecretStr | None = None
    gemini_model: str = "gemini-4-hydrogen"

    # Canal ativo (Fase 2+)
    active_channel: str = "telegram"

    # Segurança / Whitelist (Fase 2+)
    allowed_user_phone: str | None = None
    allowed_telegram_user_id: str | None = None
    webhook_secret: SecretStr | None = None

    # WhatsApp via Evolution API (Fase 2+)
    evolution_api_url: str = "http://evolution-api:8080"
    evolution_api_key: SecretStr | None = None
    evolution_instance_name: str = "pharos"

    # Telegram Bot API (Fase 2+)
    telegram_bot_token: SecretStr | None = None
    telegram_mode: Literal["webhook", "polling"] = "webhook"

    # Proatividade, Rituais e Guardrails (Fase 2+)
    use_llm_for_rituals: bool = False
    max_messages_per_minute: int = Field(default=20, ge=1)
    max_llm_calls_per_day: int = Field(
        default=500,
        ge=1,
        validation_alias=AliasChoices("MAX_LLM_CALLS_PER_DAY", "DAILY_AI_CALL_LIMIT"),
    )
    llm_timeout_seconds: float = Field(default=30.0, gt=0.0)
    llm_max_retries: int = Field(default=2, ge=0)
    proactive_min_interval_seconds: float = Field(default=2.0, ge=0.0)
    proactive_max_per_minute: int = Field(default=5, ge=1)
    scheduler_interval_seconds: int = Field(default=60, ge=1)
    enable_scheduler: bool = True
    dry_run: bool = False

    # Observabilidade externa (Fase 3)
    healthcheck_url: str | None = None

    @property
    def timezone(self) -> ZoneInfo:
        return ZoneInfo(self.tz)

    @property
    def sqlite_path(self) -> Path:
        return self.data_dir / "state.sqlite3"

    def validate_runtime_config(self) -> None:
        """Falha rápido (RNF-MAN-04) quando configurações obrigatórias do canal estão ausentes."""
        _ = self.timezone
        if self.dry_run:
            return
        if self.active_channel == "telegram":
            missing: list[str] = []
            if not self.telegram_bot_token or not self.telegram_bot_token.get_secret_value().strip():
                missing.append("TELEGRAM_BOT_TOKEN")
            if not self.allowed_telegram_user_id or not self.allowed_telegram_user_id.strip():
                missing.append("ALLOWED_TELEGRAM_USER_ID")
            if self.telegram_mode == "webhook":
                if not self.webhook_secret or not self.webhook_secret.get_secret_value().strip():
                    missing.append("WEBHOOK_SECRET")
            if missing:
                raise ValueError(
                    f"Configuração obrigatória ausente para canal Telegram ({self.telegram_mode}): "
                    f"{', '.join(missing)}"
                )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Retorna instância singleton de Settings."""
    return Settings()
