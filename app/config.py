"""Configuração da aplicação via variáveis de ambiente (pydantic-settings)."""

from __future__ import annotations

from datetime import datetime
from functools import lru_cache
from pathlib import Path
from zoneinfo import ZoneInfo

from pydantic import SecretStr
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
    active_channel: str = "whatsapp"

    # Segurança / Whitelist (Fase 2+)
    allowed_user_phone: str | None = None
    allowed_telegram_user_id: str | None = None
    webhook_secret: SecretStr | None = None

    # WhatsApp via Evolution API (Fase 2+)
    evolution_api_url: str = "http://evolution-api:8080"
    evolution_api_key: SecretStr | None = None
    evolution_instance_name: str = "life-agent"

    # Telegram Bot API (Fase 2+)
    telegram_bot_token: SecretStr | None = None

    # Observabilidade externa (Fase 3)
    healthcheck_url: str | None = None

    @property
    def timezone(self) -> ZoneInfo:
        return ZoneInfo(self.tz)

    @property
    def sqlite_path(self) -> Path:
        return self.data_dir / "state.sqlite3"


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Retorna instância singleton de Settings."""
    return Settings()
