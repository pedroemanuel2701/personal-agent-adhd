"""Interface única de canal de mensageria, controle de ritmo e sanitização (RNF-CAN-02/06, RNF-USA-02)."""

from __future__ import annotations

import asyncio
import logging
import re
from abc import ABC, abstractmethod
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from app.config import TZ_SP, now_sp

logger = logging.getLogger(__name__)

_RE_HEADING = re.compile(r"(?m)^#{1,6}\s+")
_RE_MD_LINK = re.compile(r"\[([^\]]+)\]\((https?://[^)]+)\)")
_RE_TABLE_SEP = re.compile(r"(?m)^\s*\|?(?:\s*:?-{3,}:?\s*\|)+\s*:?-{3,}:?\s*\|?\s*$")


class ChannelDeliveryError(RuntimeError):
    """Erro transitório ou definitivo ao entregar mensagem no canal."""


@dataclass(frozen=True)
class IncomingMessage:
    """Evento normalizado recebido de qualquer canal (texto ou áudio)."""

    channel: str
    message_id: str
    sender_id: str
    chat_id: str
    text: str | None = None
    audio_file_id: str | None = None
    audio_bytes: bytes | None = None
    audio_mime_type: str = "audio/ogg"
    audio_duration_seconds: int | None = None
    caption: str | None = None
    is_group: bool = False
    is_from_bot: bool = False
    received_at: datetime = field(default_factory=now_sp)

    @property
    def has_audio(self) -> bool:
        return self.audio_bytes is not None or bool(self.audio_file_id)


def sanitize_channel_text(text: str) -> str:
    """Garante formatação compatível com mensageiros (sem tabelas, headers # ou links ocultos — RNF-USA-02)."""
    lines: list[str] = []
    for raw_line in text.splitlines():
        if _RE_TABLE_SEP.match(raw_line):
            continue
        m_head = _RE_HEADING.match(raw_line)
        if m_head:
            title = raw_line[m_head.end() :].strip().strip("*")
            lines.append(f"*{title}*" if title else "")
            continue
        line = _RE_MD_LINK.sub(r"\1 (\2)", raw_line)
        line = re.sub(r"\*\*(.+?)\*\*", r"*\1*", line)
        lines.append(line)
    return "\n".join(lines).strip()


class ProactivePacer:
    """Controla ritmo de envios proativos: mínimo 2s entre envios e no máximo 5/min (RNF-CAN-02)."""

    def __init__(
        self,
        *,
        min_interval_seconds: float = 2.0,
        max_per_minute: int = 5,
        clock: Callable[[], datetime] = now_sp,
        sleep_fn: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self.min_interval_seconds = min_interval_seconds
        self.max_per_minute = max_per_minute
        self._clock = clock
        self._sleep = sleep_fn
        self._sent_timestamps: deque[datetime] = deque()
        self._lock = asyncio.Lock()

    def _now(self) -> datetime:
        dt = self._clock()
        return dt.astimezone(TZ_SP) if dt.tzinfo else dt.replace(tzinfo=TZ_SP)

    async def wait_turn(self) -> None:
        """Aguarda o intervalo mínimo e a janela deslizante de 60s antes de um envio proativo."""
        async with self._lock:
            now = self._now()
            cutoff = now - timedelta(seconds=60)
            while self._sent_timestamps and self._sent_timestamps[0] <= cutoff:
                self._sent_timestamps.popleft()

            wait_seconds = 0.0
            if self._sent_timestamps:
                since_last = (now - self._sent_timestamps[-1]).total_seconds()
                if since_last < self.min_interval_seconds:
                    wait_seconds = max(wait_seconds, self.min_interval_seconds - since_last)

            if len(self._sent_timestamps) >= self.max_per_minute:
                oldest = self._sent_timestamps[0]
                until_slot = 60.0 - (now - oldest).total_seconds()
                if until_slot > 0:
                    wait_seconds = max(wait_seconds, until_slot)

            if wait_seconds > 0:
                await self._sleep(wait_seconds)
                now = self._now()

            self._sent_timestamps.append(now)


class MessagingChannel(ABC):
    """Contrato único de canal de mensagens (Telegram, CLI, Fake, WhatsApp futuro — RNF-CAN-06)."""

    channel_name: str = "abstract"

    @abstractmethod
    async def send_text(
        self,
        recipient_id: str,
        text: str,
        *,
        is_proactive: bool = False,
        correlation_id: str | None = None,
    ) -> None:
        """Envia uma mensagem de texto ao destinatário autorizado."""

    @abstractmethod
    def parse_webhook_payload(self, payload: dict[str, Any]) -> IncomingMessage | None:
        """Converte payload bruto de webhook em IncomingMessage normalizado (ou None se irrelevante)."""

    @abstractmethod
    async def download_audio(self, file_id: str) -> bytes:
        """Baixa o conteúdo binário de uma nota de voz/áudio em memória."""

    @abstractmethod
    async def health_check(self) -> bool:
        """Verifica conectividade/sessão do canal (RNF-OBS-03)."""

    async def close(self) -> None:  # noqa: B027
        """Libera recursos HTTP/conexões ao encerrar a aplicação."""


class InMemoryChannel(MessagingChannel):
    """Canal em memória para modo simulação (DRY_RUN — RNF-IMP-03) e testes de conformidade (RNF-CAN-06)."""

    channel_name = "memory"

    def __init__(
        self,
        *,
        pacer: ProactivePacer | None = None,
        healthy: bool = True,
        fail_next_sends: int = 0,
    ) -> None:
        self.pacer = pacer or ProactivePacer(min_interval_seconds=0.0, max_per_minute=5)
        self.healthy = healthy
        self.fail_next_sends = fail_next_sends
        self.sent_messages: list[dict[str, Any]] = []
        self.audio_store: dict[str, bytes] = {}

    async def send_text(
        self,
        recipient_id: str,
        text: str,
        *,
        is_proactive: bool = False,
        correlation_id: str | None = None,
    ) -> None:
        if is_proactive:
            await self.pacer.wait_turn()
        if self.fail_next_sends > 0:
            self.fail_next_sends -= 1
            raise ChannelDeliveryError("Falha simulada no envio do canal.")
        sanitized = sanitize_channel_text(text)
        self.sent_messages.append(
            {
                "recipient_id": recipient_id,
                "text": sanitized,
                "is_proactive": is_proactive,
                "correlation_id": correlation_id,
            }
        )
        logger.info(
            "channel_send_simulated",
            extra={
                "channel": self.channel_name,
                "correlation_id": correlation_id,
                "status": "sent",
            },
        )

    def parse_webhook_payload(self, payload: dict[str, Any]) -> IncomingMessage | None:
        if not payload or not payload.get("message_id") or not payload.get("sender_id"):
            return None
        return IncomingMessage(
            channel=self.channel_name,
            message_id=str(payload["message_id"]),
            sender_id=str(payload["sender_id"]),
            chat_id=str(payload.get("chat_id", payload["sender_id"])),
            text=payload.get("text"),
            audio_file_id=payload.get("audio_file_id"),
            audio_bytes=payload.get("audio_bytes"),
            audio_mime_type=str(payload.get("audio_mime_type", "audio/ogg")),
            audio_duration_seconds=payload.get("audio_duration_seconds"),
            caption=payload.get("caption"),
            is_group=bool(payload.get("is_group", False)),
            is_from_bot=bool(payload.get("is_from_bot", False)),
        )

    async def download_audio(self, file_id: str) -> bytes:
        if file_id not in self.audio_store:
            raise ChannelDeliveryError(f"Áudio '{file_id}' não encontrado no canal em memória.")
        return self.audio_store[file_id]

    async def health_check(self) -> bool:
        return self.healthy
