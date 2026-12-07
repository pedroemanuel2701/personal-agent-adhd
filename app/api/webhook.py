"""Webhook seguro, pipeline reativo desacoplado de canal e endpoint de saúde.

Atende:
- RNF-SEG-01: validação de WEBHOOK_SECRET em tempo constante (`hmac.compare_digest`)
- RF-ACE-01 / RNF-SEG-02: whitelist exata de remetente + bloqueio de grupos e bots
- RNF-CAN-03: deduplicação de mensagens por 7 dias e processamento em ordem
- RNF-CAN-04: resposta rápida (< 2s) com processamento assíncrono supervisionado
- RNF-SEG-07: rate limit por minuto com aviso único por janela
- RNF-OBS-03: GET /health verificando processo, scheduler, vault, SQLite e canal
"""

from __future__ import annotations

import asyncio
import hmac
import logging
from collections import deque
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any

from fastapi import APIRouter, Header, HTTPException, Request, status
from fastapi.responses import JSONResponse

from app.adapters.channel import IncomingMessage, MessagingChannel
from app.agent.brain import AgentBrain
from app.config import TZ_SP, Settings, now_sp
from app.logging_config import mask_identifier
from app.repositories.markdown_repo import MarkdownRepository
from app.repositories.state_repo import StateRepository

logger = logging.getLogger(__name__)

RATE_LIMIT_NOTICE = "Recebi muitas mensagens em sequência. Aguarde 1 minuto e tente novamente."


class MessageProcessor:
    """Pipeline reativo único (usado tanto por POST /webhook quanto por polling opcional)."""

    def __init__(
        self,
        *,
        settings: Settings,
        channel: MessagingChannel,
        brain: AgentBrain,
        state_repo: StateRepository,
        clock: Callable[[], datetime] = now_sp,
    ) -> None:
        self.settings = settings
        self.channel = channel
        self.brain = brain
        self.state_repo = state_repo
        self._clock = clock
        self._user_lock = asyncio.Lock()
        self._recent_msg_times: deque[datetime] = deque()
        self._rate_limit_notified_until: datetime | None = None

    def _now(self) -> datetime:
        dt = self._clock()
        return dt.astimezone(TZ_SP) if dt.tzinfo else dt.replace(tzinfo=TZ_SP)

    def is_authorized(self, msg: IncomingMessage) -> bool:
        """Valida whitelist exata e proteção contra grupos/laços (RF-ACE-01, RNF-SEG-02)."""
        if msg.is_group or msg.is_from_bot:
            return False
        if msg.channel == "whatsapp":
            allowed = (self.settings.allowed_user_phone or "").strip()
        else:
            allowed = (self.settings.allowed_telegram_user_id or "").strip()
        if not allowed:
            return False
        return hmac.compare_digest(msg.sender_id.strip(), allowed)

    def _check_rate_limit(self, now: datetime) -> tuple[bool, bool]:
        cutoff = now - timedelta(seconds=60)
        while self._recent_msg_times and self._recent_msg_times[0] <= cutoff:
            self._recent_msg_times.popleft()

        if len(self._recent_msg_times) >= self.settings.max_messages_per_minute:
            should_warn = (
                self._rate_limit_notified_until is None or now >= self._rate_limit_notified_until
            )
            if should_warn:
                self._rate_limit_notified_until = now + timedelta(seconds=60)
            return False, should_warn

        self._recent_msg_times.append(now)
        return True, False

    async def handle_message(self, msg: IncomingMessage) -> str:
        """Processa uma IncomingMessage com autorização, dedup, rate limit e ordem estrita."""
        now = self._now()
        masked = mask_identifier(msg.sender_id)

        if not self.is_authorized(msg):
            logger.warning(
                "incoming_rejected_unauthorized",
                extra={
                    "channel": msg.channel,
                    "correlation_id": msg.message_id,
                    "sender_masked": masked,
                    "status": "ignored",
                    "reason": "group_or_bot_or_unauthorized",
                },
            )
            return "ignored_unauthorized"

        is_new = self.state_repo.mark_message_processed(
            msg.message_id,
            channel=msg.channel,
            now=now,
        )
        if not is_new:
            logger.info(
                "incoming_duplicate_skipped",
                extra={
                    "channel": msg.channel,
                    "correlation_id": msg.message_id,
                    "status": "skipped",
                    "reason": "duplicate",
                },
            )
            return "duplicate"

        async with self._user_lock:
            allowed, should_warn = self._check_rate_limit(self._now())
            if not allowed:
                logger.warning(
                    "incoming_rate_limited",
                    extra={
                        "channel": msg.channel,
                        "correlation_id": msg.message_id,
                        "sender_masked": masked,
                        "status": "rate_limited",
                    },
                )
                if should_warn:
                    await self.channel.send_text(
                        msg.chat_id,
                        RATE_LIMIT_NOTICE,
                        is_proactive=False,
                        correlation_id=msg.message_id,
                    )
                return "rate_limited"

            if msg.has_audio:
                audio_bytes = msg.audio_bytes
                if audio_bytes is None and msg.audio_file_id:
                    audio_bytes = await self.channel.download_audio(msg.audio_file_id)
                if audio_bytes is None:
                    return "ignored_empty"
                reply = await self.brain.process_audio_bytes(
                    audio_bytes,
                    mime_type=msg.audio_mime_type,
                    caption=msg.caption,
                    duration_seconds=msg.audio_duration_seconds,
                )
            elif msg.text is not None and msg.text.strip():
                reply = await self.brain.process_text(msg.text)
            else:
                return "ignored_empty"

            await self.channel.send_text(
                msg.chat_id,
                reply,
                is_proactive=False,
                correlation_id=msg.message_id,
            )
            logger.info(
                "incoming_processed",
                extra={
                    "channel": msg.channel,
                    "correlation_id": msg.message_id,
                    "sender_masked": masked,
                    "status": "processed",
                },
            )
            return "processed"


def verify_webhook_secret(expected: str | None, provided: str | None) -> bool:
    """Valida token secreto do webhook em tempo constante (RNF-SEG-01)."""
    if not expected or not provided:
        return False
    return hmac.compare_digest(expected.encode("utf-8"), provided.encode("utf-8"))


def create_api_router() -> APIRouter:
    """Cria rotas `/webhook` e `/health` conectadas ao estado da aplicação."""
    router = APIRouter()

    @router.post("/webhook")
    async def receive_webhook(
        request: Request,
        x_telegram_bot_api_secret_token: str | None = Header(default=None),
        x_webhook_secret: str | None = Header(default=None),
    ) -> dict[str, str]:
        settings: Settings = request.app.state.settings
        expected_secret = (
            settings.webhook_secret.get_secret_value() if settings.webhook_secret else None
        )
        provided = x_telegram_bot_api_secret_token or x_webhook_secret

        if not verify_webhook_secret(expected_secret, provided):
            logger.warning(
                "webhook_auth_failed",
                extra={"status": "rejected", "reason": "invalid_secret"},
            )
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Unauthorized",
            )

        try:
            payload: dict[str, Any] = await request.json()
        except Exception as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Invalid JSON payload",
            ) from exc

        channel: MessagingChannel = request.app.state.channel
        processor: MessageProcessor = request.app.state.processor
        bg_tasks: set[asyncio.Task[Any]] = request.app.state.background_tasks

        incoming = channel.parse_webhook_payload(payload)
        if incoming is None:
            return {"status": "ignored"}

        async def _run_supervised(message: IncomingMessage) -> None:
            try:
                await processor.handle_message(message)
            except Exception as exc:
                logger.error(
                    "webhook_background_error",
                    extra={
                        "correlation_id": message.message_id,
                        "status": "failed",
                        "reason": type(exc).__name__,
                    },
                )

        task = asyncio.create_task(_run_supervised(incoming))
        bg_tasks.add(task)
        task.add_done_callback(bg_tasks.discard)
        return {"status": "accepted"}

    @router.get("/health")
    async def health_check(request: Request) -> JSONResponse:
        """Verifica saúde real: processo, agendador, vault, SQLite e canal (RNF-OBS-03)."""
        settings: Settings = request.app.state.settings
        markdown_repo: MarkdownRepository = request.app.state.markdown_repo
        state_repo: StateRepository = request.app.state.state_repo
        channel: MessagingChannel = request.app.state.channel
        clock: Callable[[], datetime] = request.app.state.clock
        scheduler_running: bool = bool(getattr(request.app.state, "scheduler_running", False))

        vault_ok = True
        try:
            await markdown_repo.read_agenda(auto_assign_ids=False)
        except Exception:
            vault_ok = False

        state_ok = False
        try:
            state_ok = state_repo.health_check()
        except Exception:
            state_ok = False

        last_tick = state_repo.get_last_scheduler_tick() if state_ok else None
        now = clock()
        if not settings.enable_scheduler:
            scheduler_ok = True
        elif not scheduler_running:
            scheduler_ok = False
        elif last_tick is None:
            scheduler_ok = True
        else:
            max_stale = max(300, settings.scheduler_interval_seconds * 5)
            scheduler_ok = (now - last_tick).total_seconds() <= max_stale

        channel_ok = await channel.health_check()

        all_ok = vault_ok and state_ok and scheduler_ok and channel_ok
        body = {
            "status": "ok" if all_ok else "degraded",
            "checks": {
                "process": True,
                "scheduler": scheduler_ok,
                "vault": vault_ok,
                "state_db": state_ok,
                "channel": channel_ok,
            },
            "last_scheduler_tick": last_tick.isoformat() if last_tick else None,
        }
        code = status.HTTP_200_OK if all_ok else status.HTTP_503_SERVICE_UNAVAILABLE
        return JSONResponse(content=body, status_code=code)

    return router
