"""Testes de Requisitos Não Funcionais transversais da Fase 2.

Cobre:
- RNF-SEG-01 (comparação de token em tempo constante com hmac.compare_digest em webhook.py)
- RNF-SEG-08 + RNF-OBS-01 (mascaramento de telefone/ID últimos 4 dígitos + JSON estruturado)
- RNF-PRI-04 (rotina automática de retenção: undo_log > 90d, dedup > 7d, confirmações expiradas)
- RNF-DIS-06 + RNF-IA-06 (falha da IA tenta máx. 2 retries com backoff crescente, avisa usuário, 0 escrita parcial)
- RNF-IA-04 (rejeição de áudio > 2 min com mensagem orientando texto)
- RNF-CUS-01 + RNF-SEG-07 (teto diário de IA: aviso em 80% no log, suspensão em 100% mantendo atalhos/alertas)
- RNF-MAN-04 (validate_runtime_config falha rápido quando credenciais obrigatórias do Telegram faltam)
"""

from __future__ import annotations

import json
import logging
import shutil
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from app.agent.brain import (
    AUDIO_TOO_LONG_MESSAGE,
    LLM_QUOTA_REACHED_MESSAGE,
    LLM_UNAVAILABLE_MESSAGE,
    AgentBrain,
)
from app.config import TZ_SP, Settings
from app.repositories.markdown_repo import MarkdownRepository
from app.repositories.state_repo import StateRepository

pytestmark = pytest.mark.fase2

REPO_ROOT = Path(__file__).resolve().parent.parent
VAULT_EXAMPLE = REPO_ROOT / "vault.example"
FIXED_NOW = datetime(2026, 12, 10, 10, 0, tzinfo=TZ_SP)


def test_rnf_seg_01_webhook_usa_comparacao_em_tempo_constante() -> None:
    """RNF-SEG-01: autenticação do webhook usa hmac.compare_digest (tempo constante)."""
    pytest.importorskip("app.api.webhook", reason="Fase 2: app/api/webhook.py ainda não implementado")
    webhook_src = (REPO_ROOT / "app" / "api" / "webhook.py").read_text(encoding="utf-8")
    assert "compare_digest" in webhook_src, (
        "app/api/webhook.py deve usar hmac.compare_digest ou secrets.compare_digest"
    )


def test_rnf_seg_08_rnf_obs_01_mascaramento_e_log_json_estruturado() -> None:
    """RNF-SEG-08 + RNF-OBS-01: mask_identifier preserva só últimos 4 dígitos e formatter gera JSON válido."""
    log_mod = pytest.importorskip(
        "app.logging_config",
        reason="Fase 2: app/logging_config.py ainda não implementado",
    )

    assert log_mod.mask_identifier("5511999991234") == "***1234"
    assert log_mod.mask_identifier("1234") == "***"
    assert log_mod.mask_identifier(None) == "***"

    formatter = log_mod.StructuredJsonFormatter()
    record = logging.LogRecord(
        name="app.proactive.scheduler",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg="alert_sent",
        args=(),
        exc_info=None,
    )
    record.correlation_id = "alert:a1b2c3:compromisso_15m"
    record.block_id = "a1b2c3"
    record.status = "sent"

    parsed = json.loads(formatter.format(record))
    assert parsed["message"] == "alert_sent"
    assert parsed["correlation_id"] == "alert:a1b2c3:compromisso_15m"
    assert parsed["block_id"] == "a1b2c3"
    assert parsed["status"] == "sent"
    assert "-03:00" in parsed["timestamp"] or "-02:00" in parsed["timestamp"]


def test_rnf_pri_04_rotina_de_retencao_limpa_undo_90d_e_dedup_7d(tmp_path: Path) -> None:
    """RNF-PRI-04 + RNF-CAN-03: prune_retention apaga trilha > 90 dias e dedup > 7 dias mantendo recentes."""
    db_path = tmp_path / "state.sqlite3"
    repo = StateRepository(db_path)

    old_95d = FIXED_NOW - timedelta(days=95)
    recent_10d = FIXED_NOW - timedelta(days=10)
    old_9d = FIXED_NOW - timedelta(days=9)
    recent_2d = FIXED_NOW - timedelta(days=2)

    repo.record_undo(
        file_name="agenda.md",
        block_id="old001",
        operation="create",
        previous_line=None,
        new_line="- [ ] Antigo | tarefa ^old001",
        now=old_95d,
    )
    repo.record_undo(
        file_name="agenda.md",
        block_id="new001",
        operation="create",
        previous_line=None,
        new_line="- [ ] Recente | tarefa ^new001",
        now=recent_10d,
    )
    assert repo.mark_message_processed("msg_old", channel="telegram", now=old_9d) is True
    assert repo.mark_message_processed("msg_old", channel="telegram", now=old_9d) is False  # duplicado
    assert repo.mark_message_processed("msg_recent", channel="telegram", now=recent_2d) is True

    stats = repo.prune_retention(now=FIXED_NOW, undo_days=90, dedup_days=7)
    assert stats["undo_log"] == 1
    assert stats["processed_messages"] == 1

    with closing(sqlite3.connect(db_path)) as conn:
        undo_ids = [r[0] for r in conn.execute("SELECT block_id FROM undo_log").fetchall()]
    assert undo_ids == ["new001"]
    assert repo.is_message_processed("msg_old") is False
    assert repo.is_message_processed("msg_recent") is True


@pytest.mark.asyncio
async def test_rnf_dis_06_rnf_ia_06_falha_ia_com_2_retries_backoff_e_zero_gravacao_parcial(
    tmp_path: Path,
) -> None:
    """RNF-DIS-06 + RNF-IA-06: falha da IA tenta no máx. 2 retries crescentes, avisa e não grava nada."""
    vault = tmp_path / "vault"
    shutil.copytree(VAULT_EXAMPLE, vault)
    settings = Settings(
        _env_file=None,  # type: ignore[call-arg]
        vault_dir=vault,
        data_dir=tmp_path / "data",
        llm_timeout_seconds=30.0,
        llm_max_retries=2,
    )

    attempts = 0
    backoff_waits: list[float] = []

    class _AlwaysFailingClient:
        def __init__(self) -> None:
            self.interactions = self

        def create(self, **kwargs: Any) -> Any:
            nonlocal attempts
            attempts += 1
            raise TimeoutError("Gemini timeout simulado")

    async def _record_sleep(delay: float) -> None:
        backoff_waits.append(delay)

    md_repo = MarkdownRepository(vault)
    before_agenda = md_repo.agenda_path.read_text(encoding="utf-8")

    brain = AgentBrain(
        settings=settings,
        markdown_repo=md_repo,
        state_repo=StateRepository(settings.sqlite_path),
        client=_AlwaysFailingClient(),  # type: ignore[arg-type]
        clock=lambda: FIXED_NOW,
        sleep_fn=_record_sleep,
    )

    reply = await brain.process_text("Marca dentista amanhã às 15h")
    assert attempts == 3  # 1 tentativa inicial + 2 retries
    assert len(backoff_waits) == 2 and backoff_waits[1] > backoff_waits[0]
    assert reply == LLM_UNAVAILABLE_MESSAGE
    assert md_repo.agenda_path.read_text(encoding="utf-8") == before_agenda


@pytest.mark.asyncio
async def test_rnf_ia_04_rejeita_audio_acima_de_2_minutos_sem_chamar_llm(tmp_path: Path) -> None:
    """RNF-IA-04: nota de voz > 120s é rejeitada com orientação clara sem chamar a IA."""
    vault = tmp_path / "vault"
    shutil.copytree(VAULT_EXAMPLE, vault)
    settings = Settings(_env_file=None, vault_dir=vault, data_dir=tmp_path / "data")  # type: ignore[call-arg]
    called = False

    class _FailIfCalledClient:
        def __init__(self) -> None:
            self.interactions = self

        def create(self, **kwargs: Any) -> Any:
            nonlocal called
            called = True
            return SimpleNamespace(id="x", steps=[], output_text="x")

    brain = AgentBrain(
        settings=settings,
        markdown_repo=MarkdownRepository(vault),
        state_repo=StateRepository(settings.sqlite_path),
        client=_FailIfCalledClient(),  # type: ignore[arg-type]
        clock=lambda: FIXED_NOW,
    )
    reply = await brain.process_audio_bytes(b"OggS-long", duration_seconds=125)
    assert called is False
    assert reply == AUDIO_TOO_LONG_MESSAGE


@pytest.mark.asyncio
async def test_rnf_cus_01_orcamento_ia_loga_80_e_suspende_em_100_mantendo_atalhos(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """RNF-CUS-01 + RNF-SEG-07: alerta em 80% do teto diário; em 100% suspende LLM mas atalhos seguem."""
    vault = tmp_path / "vault"
    shutil.copytree(VAULT_EXAMPLE, vault)
    st_repo = StateRepository(tmp_path / "state.sqlite3")
    settings = Settings(
        _env_file=None,  # type: ignore[call-arg]
        vault_dir=vault,
        data_dir=tmp_path / "data",
        max_llm_calls_per_day=10,
    )
    calls = 0

    class _OkClient:
        def __init__(self) -> None:
            self.interactions = self

        def create(self, **kwargs: Any) -> Any:
            nonlocal calls
            calls += 1
            return SimpleNamespace(id=f"i_{calls}", steps=[], output_text="Ok.")

    brain = AgentBrain(
        settings=settings,
        markdown_repo=MarkdownRepository(vault),
        state_repo=st_repo,
        client=_OkClient(),  # type: ignore[arg-type]
        clock=lambda: FIXED_NOW,
    )

    for _ in range(7):
        st_repo.increment_llm_calls(FIXED_NOW)

    with caplog.at_level(logging.WARNING, logger="app.agent.brain"):
        await brain.process_text("Oi")
    assert "llm_quota_80_percent" in caplog.text

    while st_repo.get_llm_calls_today(FIXED_NOW) < 10:
        st_repo.increment_llm_calls(FIXED_NOW)
    calls_before = calls

    reply_100 = await brain.process_text("Oi de novo")
    assert calls == calls_before
    assert reply_100 == LLM_QUOTA_REACHED_MESSAGE

    # Mesmo com cota de IA em 100%, atalho curto 'ok' continua funcionando sem IA!
    st_repo.record_sent_alert("a1b2c3", "compromisso_15m", now=FIXED_NOW - timedelta(minutes=2))
    shortcut_reply = await brain.process_text("ok")
    assert calls == calls_before
    assert "pendente" in shortcut_reply.lower()


def test_rnf_man_04_validate_runtime_config_falha_rapido_sem_credenciais_telegram() -> None:
    """RNF-MAN-04: validate_runtime_config impede inicialização se faltam credenciais do Telegram."""
    bad = Settings(
        _env_file=None,  # type: ignore[call-arg]
        active_channel="telegram",
        telegram_mode="webhook",
        dry_run=False,
    )
    with pytest.raises(ValueError, match="TELEGRAM_BOT_TOKEN"):
        bad.validate_runtime_config()

    # Em modo dry_run=True não exige credenciais (RNF-IMP-03)
    dry = bad.model_copy(update={"dry_run": True})
    dry.validate_runtime_config()
