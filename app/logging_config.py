"""Logging estruturado sem PII para o Pharos (RNF-OBS-01, RNF-SEG-08)."""

from __future__ import annotations

import json
import logging
from datetime import datetime
from typing import Any

from app.config import TZ_SP

_STRUCTURED_EXTRA_KEYS: tuple[str, ...] = (
    "correlation_id",
    "block_id",
    "stage",
    "status",
    "reason",
    "ritual_type",
    "sender_masked",
    "channel",
    "attempt",
    "duration_ms",
)


def mask_identifier(raw: str | int | None) -> str:
    """Mascara telefone ou ID de usuário preservando no máximo os 4 últimos caracteres (RNF-SEG-08)."""
    if raw is None:
        return "***"
    text = str(raw).strip()
    if len(text) <= 4:
        return "***"
    return f"***{text[-4:]}"


class StructuredJsonFormatter(logging.Formatter):
    """Formata registros de log como JSON de uma linha com metadados operacionais sem PII."""

    def format(self, record: logging.LogRecord) -> str:
        ts = datetime.fromtimestamp(record.created, tz=TZ_SP).isoformat()
        payload: dict[str, Any] = {
            "timestamp": ts,
            "level": record.levelname,
            "logger": record.name,
            "module": record.module,
            "message": record.getMessage(),
        }
        for key in _STRUCTURED_EXTRA_KEYS:
            value = getattr(record, key, None)
            if value is not None:
                payload[key] = value
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        return json.dumps(payload, ensure_ascii=False)


def configure_logging(level: str = "INFO") -> None:
    """Configura o logger raiz da aplicação `app` com saída JSON estruturada."""
    app_logger = logging.getLogger("app")
    app_logger.setLevel(getattr(logging, level.upper(), logging.INFO))
    if not app_logger.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(StructuredJsonFormatter())
        app_logger.addHandler(handler)
    app_logger.propagate = False
