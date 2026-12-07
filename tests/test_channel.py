"""Testes unitários de app/adapters/channel.py e app/adapters/telegram.py (Fase 2).

Cobre:
- RNF-CAN-06 (interface única MessagingChannel + conformidade InMemoryChannel e TelegramChannel)
- RNF-CAN-02 (ProactivePacer: intervalo mínimo 2 s e janela deslizante de 5/min)
- RNF-USA-02 (sanitize_channel_text: remove tabelas, cabeçalhos # e links ocultos; HTML seguro no Telegram)
- RF-CON-02 (parse e download de nota de voz .ogg/Opus no Telegram)
- RF-ACE-01 + RNF-SEG-02 (distinção de chat privado, grupo e mensagem de bot no payload)
- RNF-SEG-04 + RNF-SEG-08 (TELEGRAM_BOT_TOKEN nunca aparece nos logs)
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Any

import pytest

from app.config import TZ_SP

pytestmark = pytest.mark.fase2

channel_mod = pytest.importorskip(
    "app.adapters.channel",
    reason="Fase 2: app/adapters/channel.py ainda não implementado",
)
telegram_mod = pytest.importorskip(
    "app.adapters.telegram",
    reason="Fase 2: app/adapters/telegram.py ainda não implementado",
)
httpx = pytest.importorskip("httpx", reason="Fase 2: httpx ainda não instalado")


def _make_mock_telegram_channel(token: str = "123456:FAKE-TELEGRAM-SECRET-TOKEN"):
    requests_seen: list[httpx.Request] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        requests_seen.append(request)
        path = request.url.path
        if path.endswith("/sendMessage"):
            return httpx.Response(200, json={"ok": True, "result": {"message_id": 777}})
        if path.endswith("/getMe"):
            return httpx.Response(200, json={"ok": True, "result": {"id": 999, "is_bot": True}})
        if path.endswith("/getFile"):
            return httpx.Response(
                200, json={"ok": True, "result": {"file_path": "voice/file_42.ogg"}}
            )
        if "/file/bot" in path and path.endswith("voice/file_42.ogg"):
            return httpx.Response(200, content=b"OggS-telegram-opus-audio")
        return httpx.Response(404, json={"ok": False})

    client = httpx.AsyncClient(transport=httpx.MockTransport(_handler))
    pacer = channel_mod.ProactivePacer(min_interval_seconds=0.0, max_per_minute=5)
    ch = telegram_mod.TelegramChannel(bot_token=token, http_client=client, pacer=pacer)
    return ch, client, requests_seen


@pytest.mark.asyncio
@pytest.mark.parametrize("impl", ["memory", "telegram"])
async def test_rnf_can_06_conformidade_interface_messaging_channel(impl: str) -> None:
    """RNF-CAN-06: mesma suíte de conformidade passa em InMemoryChannel e TelegramChannel."""
    client = None
    if impl == "memory":
        ch = channel_mod.InMemoryChannel()
        ch.audio_store["file_42"] = b"OggS-memory-audio"
    else:
        ch, client, _ = _make_mock_telegram_channel()

    try:
        assert isinstance(ch, channel_mod.MessagingChannel)
        await ch.send_text("123456789", "Olá *Pharos*", is_proactive=False)
        assert await ch.health_check() is True

        audio_bytes = await ch.download_audio("file_42")
        assert audio_bytes.startswith(b"OggS")
    finally:
        if client is not None:
            await client.aclose()


def test_rnf_usa_02_sanitize_channel_text_e_html_telegram() -> None:
    """RNF-USA-02: remove tabelas, títulos # e links ocultos; converte negrito para HTML seguro."""
    raw = (
        "## Resumo do dia\n"
        "| Col1 | Col2 |\n"
        "| :--- | :--- |\n"
        "Veja [site](https://exemplo.com) com **urgência** <script>"
    )
    sanitized = channel_mod.sanitize_channel_text(raw)
    assert "##" not in sanitized
    assert "| :---" not in sanitized
    assert "[site](" not in sanitized
    assert "site (https://exemplo.com)" in sanitized
    assert "*Resumo do dia*" in sanitized
    assert "*urgência*" in sanitized

    tg_html = telegram_mod.markdown_bold_to_telegram_html(sanitized)
    assert "<b>urgência</b>" in tg_html
    assert "&lt;script&gt;" in tg_html


@pytest.mark.asyncio
async def test_rnf_can_02_proactive_pacer_intervalo_2s_e_teto_5_por_minuto() -> None:
    """RNF-CAN-02: ProactivePacer impõe >= 2 s entre envios e bloqueia 6º envio na janela de 60 s."""
    current = datetime(2026, 12, 10, 10, 0, 0, tzinfo=TZ_SP)
    sleeps: list[float] = []

    async def _fake_sleep(seconds: float) -> None:
        nonlocal current
        sleeps.append(seconds)
        current = current + timedelta(seconds=seconds)

    pacer = channel_mod.ProactivePacer(
        min_interval_seconds=2.0,
        max_per_minute=5,
        clock=lambda: current,
        sleep_fn=_fake_sleep,
    )

    for _ in range(6):
        await pacer.wait_turn()

    # Envios 2..5 aguardam 2s cada; envio 6 aguarda o restante da janela de 60s (~52s)
    assert len(sleeps) == 5
    assert sleeps[:4] == [2.0, 2.0, 2.0, 2.0]
    assert sleeps[4] >= 50.0


def test_telegram_parse_webhook_payload_texto_audio_grupo_e_bot() -> None:
    """RF-CON-02 + RNF-SEG-02: interpreta texto, voz .ogg, grupo e mensagem de bot corretamente."""
    ch = telegram_mod.TelegramChannel(bot_token="123:TEST")

    text_update: dict[str, Any] = {
        "update_id": 1001,
        "message": {
            "message_id": 50,
            "from": {"id": 123456789, "is_bot": False},
            "chat": {"id": 123456789, "type": "private"},
            "date": 1796900000,
            "text": "O que tenho hoje?",
        },
    }
    parsed_text = ch.parse_webhook_payload(text_update)
    assert parsed_text is not None
    assert parsed_text.sender_id == "123456789"
    assert parsed_text.text == "O que tenho hoje?"
    assert parsed_text.is_group is False
    assert parsed_text.is_from_bot is False

    voice_update: dict[str, Any] = {
        "update_id": 1002,
        "message": {
            "message_id": 51,
            "from": {"id": 123456789, "is_bot": False},
            "chat": {"id": 123456789, "type": "private"},
            "date": 1796900010,
            "voice": {"file_id": "file_42", "mime_type": "audio/ogg", "duration": 8},
        },
    }
    parsed_voice = ch.parse_webhook_payload(voice_update)
    assert parsed_voice is not None
    assert parsed_voice.has_audio is True
    assert parsed_voice.audio_file_id == "file_42"
    assert parsed_voice.audio_mime_type == "audio/ogg"
    assert parsed_voice.audio_duration_seconds == 8

    group_update: dict[str, Any] = {
        "update_id": 1003,
        "message": {
            "message_id": 52,
            "from": {"id": 123456789, "is_bot": False},
            "chat": {"id": -100999888, "type": "supergroup"},
            "date": 1796900020,
            "text": "oi grupo",
        },
    }
    parsed_group = ch.parse_webhook_payload(group_update)
    assert parsed_group is not None and parsed_group.is_group is True

    bot_update: dict[str, Any] = {
        "update_id": 1004,
        "message": {
            "message_id": 53,
            "from": {"id": 999, "is_bot": True},
            "chat": {"id": 123456789, "type": "private"},
            "date": 1796900030,
            "text": "eco do bot",
        },
    }
    parsed_bot = ch.parse_webhook_payload(bot_update)
    assert parsed_bot is not None and parsed_bot.is_from_bot is True

    assert ch.parse_webhook_payload({"update_id": 1005}) is None


@pytest.mark.asyncio
async def test_rnf_seg_04_08_telegram_token_nunca_vaza_nos_logs(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """RNF-SEG-04/08: TELEGRAM_BOT_TOKEN nunca aparece nos logs durante envio ou download."""
    secret_token = "987654:SUPER-SECRET-BOT-TOKEN-XYZ"
    ch, client, _ = _make_mock_telegram_channel(token=secret_token)
    try:
        with caplog.at_level(logging.DEBUG, logger="app"):
            await ch.send_text("123456789", "Lembrete teste")
            await ch.download_audio("file_42")
        assert secret_token not in caplog.text
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_telegram_erros_dry_run_audio_e_polling() -> None:
    """Cobre dry_run, parse de audio, get_updates (polling) e tratamento de erros HTTP/API."""
    # 1. Dry-run não faz chamadas HTTP e health_check retorna True
    dry_ch = telegram_mod.TelegramChannel(bot_token="123:DRY", dry_run=True)
    await dry_ch.send_text("123456", "Teste dry-run", is_proactive=False)
    assert await dry_ch.health_check() is True
    await dry_ch.close()

    # 2. Parse de campo `audio` (além de `voice`) e payload inválido
    audio_upd = {
        "update_id": 2001,
        "message": {
            "message_id": 90,
            "from": {"id": 123456789, "is_bot": False},
            "chat": {"id": 123456789, "type": "private"},
            "audio": {"file_id": "aud_1", "mime_type": "audio/mpeg", "duration": 12},
            "caption": "recado",
        },
    }
    parsed_audio = dry_ch.parse_webhook_payload(audio_upd)
    assert parsed_audio is not None
    assert parsed_audio.audio_file_id == "aud_1"
    assert parsed_audio.audio_mime_type == "audio/mpeg"
    assert parsed_audio.caption == "recado"
    assert dry_ch.parse_webhook_payload("not-a-dict") is None  # type: ignore[arg-type]
    assert dry_ch.parse_webhook_payload({"message": {"chat": {}, "from": {}}}) is None

    # 3. Polling get_updates + erros HTTP/API em sendMessage, getFile, getUpdates e getMe
    mode = {"status": 200, "ok": True}

    def _handler(request: httpx.Request) -> httpx.Response:
        if mode.get("raise_net"):
            raise httpx.ConnectError("network down")
        path = request.url.path
        if path.endswith("/getUpdates"):
            if mode["status"] >= 400:
                return httpx.Response(mode["status"], json={"ok": False})
            return httpx.Response(200, json={"ok": mode["ok"], "result": [{"update_id": 10}]})
        if path.endswith("/getMe"):
            return httpx.Response(mode["status"], json={"ok": mode["ok"]})
        if path.endswith("/sendMessage"):
            return httpx.Response(mode["status"], json={"ok": mode["ok"], "description": "bad"})
        if path.endswith("/getFile"):
            return httpx.Response(mode["status"], json={"ok": mode["ok"], "result": {}})
        return httpx.Response(500)

    client = httpx.AsyncClient(transport=httpx.MockTransport(_handler))
    ch = telegram_mod.TelegramChannel(
        bot_token="123:ERR",
        http_client=client,
        pacer=channel_mod.ProactivePacer(min_interval_seconds=0.0, max_per_minute=10),
    )
    try:
        updates = await ch.get_updates(offset=5, timeout_seconds=1)
        assert updates == [{"update_id": 10}]

        mode["ok"] = False
        assert await ch.get_updates() == []
        assert await ch.health_check() is False
        with pytest.raises(channel_mod.ChannelDeliveryError):
            await ch.send_text("123", "oi")
        with pytest.raises(channel_mod.ChannelDeliveryError):
            await ch.download_audio("file_x")

        mode["status"] = 500
        assert await ch.health_check() is False
        with pytest.raises(channel_mod.ChannelDeliveryError):
            await ch.send_text("123", "oi", is_proactive=True)
        with pytest.raises(channel_mod.ChannelDeliveryError):
            await ch.download_audio("file_x")
        with pytest.raises(channel_mod.ChannelDeliveryError):
            await ch.get_updates()

        mode["raise_net"] = True
        assert await ch.health_check() is False
        with pytest.raises(channel_mod.ChannelDeliveryError):
            await ch.send_text("123", "oi")
        with pytest.raises(channel_mod.ChannelDeliveryError):
            await ch.download_audio("file_x")
        with pytest.raises(channel_mod.ChannelDeliveryError):
            await ch.get_updates()
    finally:
        await client.aclose()
