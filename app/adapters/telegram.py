"""Adaptador oficial da Telegram Bot API com httpx assíncrono (Fase 2)."""

from __future__ import annotations

import html
import logging
import re
from typing import Any

import httpx

from app.adapters.channel import (
    ChannelDeliveryError,
    IncomingMessage,
    MessagingChannel,
    ProactivePacer,
    sanitize_channel_text,
)
from app.logging_config import mask_identifier

logger = logging.getLogger(__name__)

_TELEGRAM_API_BASE = "https://api.telegram.org"
_RE_SINGLE_STAR_BOLD = re.compile(r"\*([^*\n]+)\*")


def markdown_bold_to_telegram_html(text: str) -> str:
    """Converte `*negrito*` simples para HTML seguro do Telegram sem quebrar com `_` ou `<`."""
    escaped = html.escape(text, quote=False)
    return _RE_SINGLE_STAR_BOLD.sub(r"<b>\1</b>", escaped)


class TelegramChannel(MessagingChannel):
    """Implementação da Telegram Bot API via httpx assíncrono (webhook e polling opcional)."""

    channel_name = "telegram"

    def __init__(
        self,
        *,
        bot_token: str,
        pacer: ProactivePacer | None = None,
        http_client: httpx.AsyncClient | None = None,
        api_base: str = _TELEGRAM_API_BASE,
        dry_run: bool = False,
    ) -> None:
        self._bot_token = bot_token
        self._api_base = api_base.rstrip("/")
        self._dry_run = dry_run
        self.pacer = pacer or ProactivePacer()
        self._owns_client = http_client is None
        self._client = http_client or httpx.AsyncClient(timeout=httpx.Timeout(15.0))

    @property
    def _bot_url(self) -> str:
        return f"{self._api_base}/bot{self._bot_token}"

    @property
    def _file_url(self) -> str:
        return f"{self._api_base}/file/bot{self._bot_token}"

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

        sanitized = sanitize_channel_text(text)
        if self._dry_run:
            logger.info(
                "telegram_send_dry_run",
                extra={
                    "channel": self.channel_name,
                    "correlation_id": correlation_id,
                    "sender_masked": mask_identifier(recipient_id),
                    "status": "dry_run",
                },
            )
            return

        payload = {
            "chat_id": str(recipient_id),
            "text": markdown_bold_to_telegram_html(sanitized),
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        }
        try:
            resp = await self._client.post(f"{self._bot_url}/sendMessage", json=payload)
            if resp.status_code >= 400:
                raise ChannelDeliveryError(f"Telegram sendMessage HTTP {resp.status_code}")
            body = resp.json()
            if not body.get("ok"):
                raise ChannelDeliveryError(
                    f"Telegram sendMessage erro: {body.get('description', 'desconhecido')}"
                )
        except httpx.HTTPError as exc:
            logger.error(
                "telegram_send_failed",
                extra={
                    "channel": self.channel_name,
                    "correlation_id": correlation_id,
                    "status": "failed",
                    "reason": type(exc).__name__,
                },
            )
            raise ChannelDeliveryError(f"Erro HTTP ao enviar via Telegram: {type(exc).__name__}") from exc

        logger.info(
            "telegram_send_ok",
            extra={
                "channel": self.channel_name,
                "correlation_id": correlation_id,
                "sender_masked": mask_identifier(recipient_id),
                "status": "sent",
            },
        )

    def parse_webhook_payload(self, payload: dict[str, Any]) -> IncomingMessage | None:
        """Extrai mensagem privada de texto ou áudio (.ogg Opus) de um Update do Telegram."""
        if not isinstance(payload, dict):
            return None

        message = payload.get("message")
        if not isinstance(message, dict):
            return None

        sender = message.get("from")
        chat = message.get("chat")
        if not isinstance(sender, dict) or not isinstance(chat, dict):
            return None

        sender_id_raw = sender.get("id")
        chat_id_raw = chat.get("id")
        if sender_id_raw is None or chat_id_raw is None:
            return None

        chat_type = str(chat.get("type", "")).lower()
        is_group = chat_type != "private"
        is_from_bot = bool(sender.get("is_bot", False))

        msg_id = message.get("message_id")
        update_id = payload.get("update_id")
        if msg_id is not None:
            dedup_id = f"tg:{chat_id_raw}:{msg_id}"
        elif update_id is not None:
            dedup_id = f"tg:upd:{update_id}"
        else:
            return None

        text = message.get("text")
        caption = message.get("caption")
        audio_file_id: str | None = None
        audio_mime = "audio/ogg"
        audio_duration: int | None = None

        voice = message.get("voice")
        audio = message.get("audio")
        if isinstance(voice, dict) and voice.get("file_id"):
            audio_file_id = str(voice["file_id"])
            audio_mime = str(voice.get("mime_type") or "audio/ogg")
            dur = voice.get("duration")
            audio_duration = int(dur) if isinstance(dur, int) else None
        elif isinstance(audio, dict) and audio.get("file_id"):
            audio_file_id = str(audio["file_id"])
            audio_mime = str(audio.get("mime_type") or "audio/ogg")
            dur = audio.get("duration")
            audio_duration = int(dur) if isinstance(dur, int) else None

        if text is None and audio_file_id is None:
            return None

        return IncomingMessage(
            channel=self.channel_name,
            message_id=dedup_id,
            sender_id=str(sender_id_raw).strip(),
            chat_id=str(chat_id_raw).strip(),
            text=str(text) if text is not None else None,
            audio_file_id=audio_file_id,
            audio_mime_type=audio_mime,
            audio_duration_seconds=audio_duration,
            caption=str(caption) if caption is not None else None,
            is_group=is_group,
            is_from_bot=is_from_bot,
        )

    async def download_audio(self, file_id: str) -> bytes:
        """Baixa nota de voz/áudio do Telegram em memória (getFile -> bytes)."""
        try:
            meta_resp = await self._client.get(
                f"{self._bot_url}/getFile",
                params={"file_id": file_id},
            )
            if meta_resp.status_code >= 400:
                raise ChannelDeliveryError(f"Telegram getFile HTTP {meta_resp.status_code}")
            meta_json = meta_resp.json()
            if not meta_json.get("ok") or not meta_json.get("result", {}).get("file_path"):
                raise ChannelDeliveryError("Telegram getFile não retornou file_path válido.")
            file_path = str(meta_json["result"]["file_path"])

            bin_resp = await self._client.get(f"{self._file_url}/{file_path}")
            if bin_resp.status_code >= 400:
                raise ChannelDeliveryError(f"Telegram download HTTP {bin_resp.status_code}")
            return bytes(bin_resp.content)
        except httpx.HTTPError as exc:
            raise ChannelDeliveryError(f"Erro HTTP ao baixar áudio do Telegram: {type(exc).__name__}") from exc

    async def get_updates(
        self,
        *,
        offset: int | None = None,
        timeout_seconds: int = 20,
    ) -> list[dict[str, Any]]:
        """Busca updates pendentes via long polling (modo opcional TELEGRAM_MODE=polling)."""
        params: dict[str, Any] = {"timeout": timeout_seconds}
        if offset is not None:
            params["offset"] = offset
        try:
            resp = await self._client.get(
                f"{self._bot_url}/getUpdates",
                params=params,
                timeout=httpx.Timeout(timeout_seconds + 10.0),
            )
            if resp.status_code >= 400:
                raise ChannelDeliveryError(f"Telegram getUpdates HTTP {resp.status_code}")
            body = resp.json()
            if not body.get("ok"):
                return []
            return list(body.get("result") or [])
        except httpx.HTTPError as exc:
            raise ChannelDeliveryError(f"Erro HTTP em getUpdates: {type(exc).__name__}") from exc

    async def health_check(self) -> bool:
        """Verifica se o bot token está ativo e a Telegram Bot API responde (RNF-OBS-03)."""
        if self._dry_run:
            return True
        try:
            resp = await self._client.get(f"{self._bot_url}/getMe")
            if resp.status_code != 200:
                return False
            body = resp.json()
            return bool(body.get("ok"))
        except Exception:
            return False

    async def close(self) -> None:
        if self._owns_client:
            await self._client.aclose()
