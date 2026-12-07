"""Testes de integração de app/api/webhook.py e app/main.py (Fase 2).

Cobre:
- RNF-SEG-01 (validação de WEBHOOK_SECRET; token ausente/incorreto -> 401 sem processar)
- RF-ACE-01 + RNF-SEG-02 (whitelist exata do remetente; ignora terceiros, grupos e próprio bot)
- RNF-CAN-03 (deduplicação persistente de eventos repetidos e processamento em ordem)
- RNF-CAN-04 (resposta rápida < 2 s mesmo com IA lenta em background)
- RNF-SEG-07 (rate limit: máx. 20 msgs/min do usuário; excedente descartado com 1 único aviso)
- RF-CON-02 + RNF-PRI-04 (nota de voz .ogg processada em memória sem gravar arquivo em disco)
- RNF-OBS-03 (GET /health verifica processo, scheduler, vault, SQLite e canal: 200 vs 503)
- RNF-SEG-03 (/docs e /openapi.json desabilitados em app_env='production')
"""

from __future__ import annotations

import asyncio
import shutil
import time as time_mod
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from app.adapters.channel import InMemoryChannel, ProactivePacer
from app.adapters.telegram import TelegramChannel
from app.agent.brain import AgentBrain
from app.api.webhook import RATE_LIMIT_NOTICE, MessageProcessor, verify_webhook_secret
from app.config import TZ_SP, Settings
from app.main import create_app
from app.repositories.markdown_repo import MarkdownRepository
from app.repositories.state_repo import StateRepository

pytestmark = pytest.mark.fase2

REPO_ROOT = Path(__file__).resolve().parent.parent
VAULT_EXAMPLE = REPO_ROOT / "vault.example"
FIXED_NOW = datetime(2026, 12, 10, 10, 0, tzinfo=TZ_SP)
WEBHOOK_TOKEN = "super-secret-webhook-token-2026"
AUTHORIZED_ID = "123456789"


class _StubBrain(AgentBrain):
    def __init__(self, *args: Any, delay_s: float = 0.0, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.delay_s = delay_s
        self.text_calls: list[str] = []
        self.audio_calls: list[bytes] = []

    async def process_text(self, user_message: str) -> str:
        self.text_calls.append(user_message)
        if self.delay_s > 0:
            await asyncio.sleep(self.delay_s)
        return f"Eco: {user_message}"

    async def process_audio_bytes(
        self,
        audio_bytes: bytes,
        *,
        mime_type: str = "audio/ogg",
        caption: str | None = None,
        duration_seconds: int | None = None,
        label: str = "nota_de_voz.ogg",
    ) -> str:
        self.audio_calls.append(audio_bytes)
        return "Entendi seu áudio."


class _TestableTelegramMemoryChannel(InMemoryChannel):
    """Combina parse oficial do TelegramChannel com armazenamento em memória (zero rede)."""

    channel_name = "telegram"

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(
            pacer=ProactivePacer(min_interval_seconds=0.0, max_per_minute=100),
            **kwargs,
        )
        self._parser = TelegramChannel(bot_token="123:TEST", dry_run=True)

    def parse_webhook_payload(self, payload: dict[str, Any]) -> Any:
        return self._parser.parse_webhook_payload(payload)


def _telegram_payload(
    *,
    update_id: int,
    message_id: int,
    sender_id: int = int(AUTHORIZED_ID),
    chat_id: int = int(AUTHORIZED_ID),
    chat_type: str = "private",
    is_bot: bool = False,
    text: str | None = "Oi",
    voice: dict[str, Any] | None = None,
) -> dict[str, Any]:
    msg: dict[str, Any] = {
        "message_id": message_id,
        "from": {"id": sender_id, "is_bot": is_bot},
        "chat": {"id": chat_id, "type": chat_type},
        "date": 1796900000,
    }
    if text is not None:
        msg["text"] = text
    if voice is not None:
        msg["voice"] = voice
    return {"update_id": update_id, "message": msg}


def _build_test_app(
    tmp_path: Path,
    *,
    app_env: str = "development",
    ai_delay_s: float = 0.0,
    max_per_min: int = 20,
):
    vault = tmp_path / "vault"
    shutil.copytree(VAULT_EXAMPLE, vault)
    settings = Settings(
        _env_file=None,  # type: ignore[call-arg]
        app_env=app_env,
        active_channel="telegram",
        telegram_mode="webhook",
        vault_dir=vault,
        data_dir=tmp_path / "data",
        allowed_telegram_user_id=AUTHORIZED_ID,
        telegram_bot_token="123:FAKE-TOKEN",
        webhook_secret=WEBHOOK_TOKEN,
        enable_scheduler=False,
        max_messages_per_minute=max_per_min,
        dry_run=True,
    )
    md_repo = MarkdownRepository(vault)
    st_repo = StateRepository(settings.sqlite_path)
    ch = _TestableTelegramMemoryChannel()
    ch.audio_store["voice_1"] = b"OggS-telegram-opus"
    brain = _StubBrain(
        settings=settings,
        markdown_repo=md_repo,
        state_repo=st_repo,
        client=SimpleNamespace(),  # type: ignore[arg-type]
        clock=lambda: FIXED_NOW,
        delay_s=ai_delay_s,
    )
    app = create_app(
        settings=settings,
        markdown_repo=md_repo,
        state_repo=st_repo,
        channel=ch,
        brain=brain,
        clock=lambda: FIXED_NOW,
    )
    return app, ch, brain


def test_rnf_seg_01_verify_webhook_secret_tempo_constante() -> None:
    """RNF-SEG-01: verify_webhook_secret rejeita None/vazio/incorreto e aceita apenas exato."""
    assert verify_webhook_secret(WEBHOOK_TOKEN, WEBHOOK_TOKEN) is True
    assert verify_webhook_secret(WEBHOOK_TOKEN, "errado") is False
    assert verify_webhook_secret(WEBHOOK_TOKEN, None) is False
    assert verify_webhook_secret(None, WEBHOOK_TOKEN) is False


@pytest.mark.asyncio
async def test_rnf_seg_01_webhook_rejeita_token_ausente_ou_incorreto(tmp_path: Path) -> None:
    """RNF-SEG-01: webhook sem token ou com token inválido retorna 401 e não processa."""
    app, ch, brain = _build_test_app(tmp_path)
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            payload = _telegram_payload(update_id=1, message_id=10, text="Anota dentista")

            r_no_token = await client.post("/webhook", json=payload)
            assert r_no_token.status_code == 401

            r_bad_token = await client.post(
                "/webhook",
                json=payload,
                headers={"X-Telegram-Bot-Api-Secret-Token": "token-errado"},
            )
            assert r_bad_token.status_code == 401

    assert brain.text_calls == []
    assert ch.sent_messages == []


@pytest.mark.asyncio
async def test_rf_ace_01_rnf_seg_02_ignora_terceiro_grupo_e_proprio_bot(tmp_path: Path) -> None:
    """RF-ACE-01 + RNF-SEG-02: terceiros, grupos e mensagens de bot são ignorados sem resposta."""
    app, ch, brain = _build_test_app(tmp_path)
    headers = {"X-Telegram-Bot-Api-Secret-Token": WEBHOOK_TOKEN}
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            await client.post(
                "/webhook",
                headers=headers,
                json=_telegram_payload(
                    update_id=10, message_id=100, sender_id=999999999, chat_id=999999999
                ),
            )
            await client.post(
                "/webhook",
                headers=headers,
                json=_telegram_payload(
                    update_id=11, message_id=101, chat_id=-100555, chat_type="supergroup"
                ),
            )
            await client.post(
                "/webhook",
                headers=headers,
                json=_telegram_payload(update_id=12, message_id=102, is_bot=True),
            )

    assert brain.text_calls == []
    assert ch.sent_messages == []


@pytest.mark.asyncio
async def test_rnf_can_03_deduplicacao_evento_duplicado_processado_uma_vez(tmp_path: Path) -> None:
    """RNF-CAN-03: mesmo evento entregue 2x pelo canal é processado exatamente 1 vez."""
    app, ch, brain = _build_test_app(tmp_path)
    headers = {"X-Telegram-Bot-Api-Secret-Token": WEBHOOK_TOKEN}
    payload = _telegram_payload(update_id=500, message_id=500, text="O que tenho hoje?")
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            r1 = await client.post("/webhook", headers=headers, json=payload)
            r2 = await client.post("/webhook", headers=headers, json=payload)
            assert r1.status_code == 200
            assert r2.status_code == 200

    assert len(brain.text_calls) == 1
    assert len(ch.sent_messages) == 1


@pytest.mark.asyncio
async def test_rnf_can_04_webhook_responde_em_menos_de_2s_com_ia_lenta(tmp_path: Path) -> None:
    """RNF-CAN-04: webhook confirma em < 2 s mesmo quando a IA demora 0,6 s."""
    app, ch, _ = _build_test_app(tmp_path, ai_delay_s=0.6)
    headers = {"X-Telegram-Bot-Api-Secret-Token": WEBHOOK_TOKEN}
    payload = _telegram_payload(update_id=600, message_id=600, text="Pergunta lenta")
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            t0 = time_mod.perf_counter()
            resp = await client.post("/webhook", headers=headers, json=payload)
            elapsed = time_mod.perf_counter() - t0
            assert resp.status_code == 200
            assert resp.json()["status"] == "accepted"
            assert elapsed < 0.5  # bem abaixo da meta de 2s

    # Ao encerrar o lifespan, a task em background foi concluída e respondeu ao usuário
    assert len(ch.sent_messages) == 1


@pytest.mark.asyncio
async def test_rnf_seg_07_rate_limit_20_por_minuto_com_unico_aviso(tmp_path: Path) -> None:
    """RNF-SEG-07: > 20 msgs/min do usuário descarta excedente enviando um único aviso."""
    app, ch, brain = _build_test_app(tmp_path, max_per_min=20)
    headers = {"X-Telegram-Bot-Api-Secret-Token": WEBHOOK_TOKEN}
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            for i in range(25):
                resp = await client.post(
                    "/webhook",
                    headers=headers,
                    json=_telegram_payload(update_id=700 + i, message_id=700 + i, text=f"msg {i}"),
                )
                assert resp.status_code == 200

    assert len(brain.text_calls) == 20
    assert len(ch.sent_messages) == 21
    notices = [m for m in ch.sent_messages if m["text"] == RATE_LIMIT_NOTICE]
    assert len(notices) == 1


@pytest.mark.asyncio
async def test_rf_con_02_rnf_pri_04_audio_processado_em_memoria_sem_sobra_em_disco(
    tmp_path: Path,
) -> None:
    """RF-CON-02 + RNF-PRI-04: nota de voz .ogg é processada em memória sem gravar áudio em disco."""
    app, ch, brain = _build_test_app(tmp_path)
    headers = {"X-Telegram-Bot-Api-Secret-Token": WEBHOOK_TOKEN}
    payload = _telegram_payload(
        update_id=800,
        message_id=800,
        text=None,
        voice={"file_id": "voice_1", "mime_type": "audio/ogg", "duration": 5},
    )
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            resp = await client.post("/webhook", headers=headers, json=payload)
            assert resp.status_code == 200

    assert brain.audio_calls == [b"OggS-telegram-opus"]
    assert list(tmp_path.rglob("*.ogg")) == []
    assert len(ch.sent_messages) == 1


@pytest.mark.asyncio
async def test_rnf_obs_03_rnf_seg_03_health_e_docs_desabilitados_em_producao(tmp_path: Path) -> None:
    """RNF-OBS-03 + RNF-SEG-03: /health reflete saúde real (200/503) e /docs desabilitado em produção."""
    app, ch, _ = _build_test_app(tmp_path, app_env="production")
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            assert (await client.get("/docs")).status_code == 404
            assert (await client.get("/openapi.json")).status_code == 404

            h_ok = await client.get("/health")
            assert h_ok.status_code == 200
            checks = h_ok.json()["checks"]
            assert checks["process"] is True
            assert checks["vault"] is True
            assert checks["state_db"] is True
            assert checks["channel"] is True

            # Canal desconectado -> 503 degraded
            ch.healthy = False
            h_bad = await client.get("/health")
            assert h_bad.status_code == 503
            assert h_bad.json()["status"] == "degraded"
            assert h_bad.json()["checks"]["channel"] is False


@pytest.mark.asyncio
async def test_rnf_can_03_message_processor_serializa_ordem_do_mesmo_usuario(
    tmp_path: Path,
) -> None:
    """RNF-CAN-03: mensagens concorrentes do mesmo remetente são processadas em ordem serializada."""
    vault = tmp_path / "vault"
    shutil.copytree(VAULT_EXAMPLE, vault)
    settings = Settings(
        _env_file=None,  # type: ignore[call-arg]
        vault_dir=vault,
        data_dir=tmp_path / "data",
        allowed_telegram_user_id=AUTHORIZED_ID,
        dry_run=True,
    )
    ch = _TestableTelegramMemoryChannel()
    st_repo = StateRepository(settings.sqlite_path)
    order: list[str] = []

    class _OrderedBrain(AgentBrain):
        async def process_text(self, user_message: str) -> str:
            if user_message == "primeira":
                await asyncio.sleep(0.05)
            order.append(user_message)
            return f"ok:{user_message}"

    brain = _OrderedBrain(
        settings=settings,
        markdown_repo=MarkdownRepository(vault),
        state_repo=st_repo,
        client=SimpleNamespace(),  # type: ignore[arg-type]
        clock=lambda: FIXED_NOW,
    )
    proc = MessageProcessor(
        settings=settings,
        channel=ch,
        brain=brain,
        state_repo=st_repo,
        clock=lambda: FIXED_NOW,
    )
    m1 = ch.parse_webhook_payload(_telegram_payload(update_id=1, message_id=1, text="primeira"))
    m2 = ch.parse_webhook_payload(_telegram_payload(update_id=2, message_id=2, text="segunda"))
    assert m1 is not None and m2 is not None

    await asyncio.gather(proc.handle_message(m1), proc.handle_message(m2))
    assert order == ["primeira", "segunda"]


@pytest.mark.asyncio
async def test_webhook_json_invalido_ignorado_e_health_vault_corrompido(tmp_path: Path) -> None:
    """Cobre 400 em JSON inválido, payload ignorado, X-Webhook-Secret e health degradado por vault."""
    app, ch, _ = _build_test_app(tmp_path)
    headers = {"X-Webhook-Secret": WEBHOOK_TOKEN}
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            r_bad_json = await client.post(
                "/webhook",
                headers={**headers, "Content-Type": "application/json"},
                content=b"{json-quebrado",
            )
            assert r_bad_json.status_code == 400

            r_ignored = await client.post("/webhook", headers=headers, json={"update_id": 9999})
            assert r_ignored.status_code == 200
            assert r_ignored.json()["status"] == "ignored"

            # Corrompe agenda.md -> /health deve retornar 503 com vault=False
            (app.state.settings.vault_dir / "agenda.md").write_bytes(b"\xff\xfe\x00corrupt")
            h_bad = await client.get("/health")
            assert h_bad.status_code == 503
            assert h_bad.json()["checks"]["vault"] is False


@pytest.mark.asyncio
async def test_telegram_polling_loop_processa_updates_e_para_limpamente(tmp_path: Path) -> None:
    """Valida modo opcional TELEGRAM_MODE=polling alimentando o mesmo MessageProcessor."""
    from app.main import _telegram_polling_loop

    vault = tmp_path / "vault"
    shutil.copytree(VAULT_EXAMPLE, vault)
    settings = Settings(
        _env_file=None,  # type: ignore[call-arg]
        vault_dir=vault,
        data_dir=tmp_path / "data",
        allowed_telegram_user_id=AUTHORIZED_ID,
        telegram_mode="polling",
        dry_run=True,
    )
    st_repo = StateRepository(settings.sqlite_path)
    sent_texts: list[str] = []
    stop_event = asyncio.Event()

    class _FakePollingTelegram(TelegramChannel):
        def __init__(self) -> None:
            super().__init__(bot_token="123:POLL", dry_run=True)
            self._served = False

        async def get_updates(
            self, *, offset: int | None = None, timeout_seconds: int = 20
        ) -> list[dict[str, Any]]:
            if self._served:
                stop_event.set()
                return []
            self._served = True
            return [_telegram_payload(update_id=42, message_id=42, text="ajuda")]

        async def send_text(
            self,
            recipient_id: str,
            text: str,
            *,
            is_proactive: bool = False,
            correlation_id: str | None = None,
        ) -> None:
            sent_texts.append(text)

    ch = _FakePollingTelegram()
    brain = _StubBrain(
        settings=settings,
        markdown_repo=MarkdownRepository(vault),
        state_repo=st_repo,
        client=SimpleNamespace(),  # type: ignore[arg-type]
        clock=lambda: FIXED_NOW,
    )
    proc = MessageProcessor(
        settings=settings,
        channel=ch,
        brain=brain,
        state_repo=st_repo,
        clock=lambda: FIXED_NOW,
    )
    await _telegram_polling_loop(ch, proc, stop_event)
    assert len(sent_texts) == 1
    assert sent_texts[0] == "Eco: ajuda"
    await ch.close()


@pytest.mark.asyncio
async def test_rf_lem_06_mensagem_reativa_durante_janela_de_silencio_responde_normalmente(
    tmp_path: Path,
) -> None:
    """RF-LEM-06: silêncio vale só para mensagens proativas; usuário escrevendo às 01:30 recebe resposta."""
    vault = tmp_path / "vault"
    shutil.copytree(VAULT_EXAMPLE, vault)
    night_clock = datetime(2026, 12, 10, 1, 30, tzinfo=TZ_SP)  # dentro de 23:00–07:30
    settings = Settings(
        _env_file=None,  # type: ignore[call-arg]
        vault_dir=vault,
        data_dir=tmp_path / "data",
        allowed_telegram_user_id=AUTHORIZED_ID,
        webhook_secret=WEBHOOK_TOKEN,
        enable_scheduler=False,
        dry_run=True,
    )
    md_repo = MarkdownRepository(vault)
    st_repo = StateRepository(settings.sqlite_path)
    ch = _TestableTelegramMemoryChannel()
    brain = _StubBrain(
        settings=settings,
        markdown_repo=md_repo,
        state_repo=st_repo,
        client=SimpleNamespace(),  # type: ignore[arg-type]
        clock=lambda: night_clock,
    )
    app = create_app(
        settings=settings,
        markdown_repo=md_repo,
        state_repo=st_repo,
        channel=ch,
        brain=brain,
        clock=lambda: night_clock,
    )
    headers = {"X-Telegram-Bot-Api-Secret-Token": WEBHOOK_TOKEN}
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            resp = await client.post(
                "/webhook",
                headers=headers,
                json=_telegram_payload(update_id=901, message_id=901, text="Anota ideia da madrugada"),
            )
            assert resp.status_code == 200

    assert len(ch.sent_messages) == 1
    assert ch.sent_messages[0]["text"] == "Eco: Anota ideia da madrugada"


@pytest.mark.asyncio
async def test_rnf_obs_03_rnf_dis_03_lifespan_scheduler_tick_atrasado_e_lock_ocupado(
    tmp_path: Path,
) -> None:
    """RNF-OBS-03 + RNF-DIS-03: lifespan com enable_scheduler=True valida tick recente, tick stale e 2ª instância."""
    vault = tmp_path / "vault"
    shutil.copytree(VAULT_EXAMPLE, vault)
    data_dir = tmp_path / "data"
    settings = Settings(
        _env_file=None,  # type: ignore[call-arg]
        vault_dir=vault,
        data_dir=data_dir,
        allowed_telegram_user_id=AUTHORIZED_ID,
        webhook_secret=WEBHOOK_TOKEN,
        enable_scheduler=True,
        scheduler_interval_seconds=60,
        dry_run=True,
    )
    st_repo = StateRepository(settings.sqlite_path)
    ch1 = _TestableTelegramMemoryChannel()
    app1 = create_app(
        settings=settings,
        markdown_repo=MarkdownRepository(vault),
        state_repo=st_repo,
        channel=ch1,
        clock=lambda: FIXED_NOW,
    )

    async with app1.router.lifespan_context(app1):
        assert app1.state.scheduler_running is True
        transport1 = httpx.ASGITransport(app=app1)
        async with httpx.AsyncClient(transport=transport1, base_url="http://test1") as client1:
            # 1. Tick recente -> 200 OK
            st_repo.set_last_scheduler_tick(FIXED_NOW - timedelta(seconds=30))
            ok_resp = await client1.get("/health")
            assert ok_resp.status_code == 200
            assert ok_resp.json()["checks"]["scheduler"] is True

            # 2. Tick atrasado (> 300s) -> 503 degraded
            st_repo.set_last_scheduler_tick(FIXED_NOW - timedelta(minutes=15))
            stale_resp = await client1.get("/health")
            assert stale_resp.status_code == 503
            assert stale_resp.json()["checks"]["scheduler"] is False

        # 3. Segunda instância simultânea encontra InstanceLock ocupado -> scheduler_running=False -> 503
        ch2 = _TestableTelegramMemoryChannel()
        app2 = create_app(
            settings=settings,
            markdown_repo=MarkdownRepository(vault),
            state_repo=st_repo,
            channel=ch2,
            clock=lambda: FIXED_NOW,
        )
        async with app2.router.lifespan_context(app2):
            assert app2.state.scheduler_running is False
            transport2 = httpx.ASGITransport(app=app2)
            async with httpx.AsyncClient(transport=transport2, base_url="http://test2") as client2:
                busy_resp = await client2.get("/health")
                assert busy_resp.status_code == 503
                assert busy_resp.json()["checks"]["scheduler"] is False
