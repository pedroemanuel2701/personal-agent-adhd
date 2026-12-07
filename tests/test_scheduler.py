"""Testes unitários de app/proactive/scheduler.py (Fase 2 — ProactiveOrchestrator e InstanceLock).

Cobre:
- RF-LEM-07 + RNF-DIS-04 (ordem enviar -> registrar; falha de envio não consome alerta; reinício não duplica)
- RNF-DIS-05 (backoff crescente 30s / 2min / 10min e promoção para recuperação consolidada após esgotar)
- RNF-DES-03 (sem sobreposição de ciclos: ciclo concorrente é pulado e registrado em log)
- RNF-DIS-03 (InstanceLock exclusivo impede duas instâncias simultâneas do agendador)
- RNF-DIS-07 (agenda.md totalmente ilegível -> não escreve nada e envia aviso imediato no canal)
- RF-RIT-04 (briefing perdido unificado com recuperação em 1 única mensagem)
- RNF-CUS-02 (24h de checagem sem conversa = zero chamadas de IA fora dos rituais)
- RNF-CAN-02 (20 alertas simultâneos consolidados sem rajada)
- RNF-OBS-01 + RNF-SEG-08 (logs estruturados com correlação e zero PII)
"""

from __future__ import annotations

import asyncio
import logging
import shutil
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from app.adapters.channel import InMemoryChannel, ProactivePacer
from app.config import TZ_SP, Settings
from app.proactive.scheduler import RETRY_BACKOFF_SECONDS, InstanceLock, ProactiveOrchestrator
from app.repositories.markdown_repo import MarkdownRepository
from app.repositories.state_repo import StateRepository

pytestmark = pytest.mark.fase2

REPO_ROOT = Path(__file__).resolve().parent.parent
VAULT_EXAMPLE = REPO_ROOT / "vault.example"


def _make_settings(tmp_path: Path, vault: Path) -> Settings:
    return Settings(
        _env_file=None,  # type: ignore[call-arg]
        active_channel="telegram",
        vault_dir=vault,
        data_dir=tmp_path / "data",
        allowed_telegram_user_id="123456789",
        use_llm_for_rituals=False,
        dry_run=True,
    )


def _fast_channel(*, fail_next_sends: int = 0) -> InMemoryChannel:
    return InMemoryChannel(
        pacer=ProactivePacer(min_interval_seconds=0.0, max_per_minute=100),
        fail_next_sends=fail_next_sends,
    )


@pytest.mark.asyncio
async def test_rf_lem_07_rnf_dis_04_enviar_antes_de_registrar_e_reinicio(tmp_path: Path) -> None:
    """RF-LEM-07 + RNF-DIS-04: falha no envio NÃO grava sent_alerts; reinício NÃO reenvia alerta entregue."""
    vault = tmp_path / "vault"
    shutil.copytree(VAULT_EXAMPLE, vault)
    settings = _make_settings(tmp_path, vault)
    md_repo = MarkdownRepository(vault)
    st_repo = StateRepository(settings.sqlite_path)

    # 14:00 do dia 10/12 -> 1h antes da Consulta Dentista (^a1b2c3 às 15:00)
    t0 = datetime(2026, 12, 10, 14, 0, tzinfo=TZ_SP)
    st_repo.record_sent_ritual("briefing", t0.date(), now=t0)

    # 1. Canal falha -> alerta NÃO é marcado em sent_alerts e entra na fila de retry
    ch_fail = _fast_channel(fail_next_sends=1)
    orch_fail = ProactiveOrchestrator(
        settings=settings,
        markdown_repo=md_repo,
        state_repo=st_repo,
        channel=ch_fail,
        clock=lambda: t0,
    )
    sum_fail = await orch_fail.run_cycle()
    assert sum_fail.alerts_failed == 1
    assert sum_fail.alerts_sent == 0
    assert st_repo.has_sent_alert("a1b2c3", "compromisso_60m") is False
    assert len(st_repo.get_all_retries()) == 1

    # 2. Canal volta após 30s -> retry entrega e agora sim grava sent_alerts
    ch_ok = _fast_channel(fail_next_sends=0)
    orch_ok = ProactiveOrchestrator(
        settings=settings,
        markdown_repo=md_repo,
        state_repo=st_repo,
        channel=ch_ok,
        clock=lambda: t0 + timedelta(seconds=31),
    )
    sum_ok = await orch_ok.run_cycle()
    assert sum_ok.retries_succeeded == 1
    assert st_repo.has_sent_alert("a1b2c3", "compromisso_60m") is True
    assert st_repo.get_all_retries() == []

    # 3. Reinício (nova instância sobre o mesmo SQLite) -> NÃO reenvia alerta já entregue
    orch_restarted = ProactiveOrchestrator(
        settings=settings,
        markdown_repo=md_repo,
        state_repo=StateRepository(settings.sqlite_path),
        channel=ch_ok,
        clock=lambda: t0 + timedelta(minutes=2),
    )
    sum_restart = await orch_restarted.run_cycle()
    assert sum_restart.alerts_sent == 0
    assert sum_restart.retries_succeeded == 0
    assert len(ch_ok.sent_messages) == 1


@pytest.mark.asyncio
async def test_rnf_dis_05_backoff_crescente_e_recuperacao_apos_falha_prolongada(
    tmp_path: Path,
) -> None:
    """RNF-DIS-05: falha prolongada aplica backoff 30s -> 2m -> 10m e consolida sem descartar alerta."""
    assert RETRY_BACKOFF_SECONDS == (30, 120, 600)

    vault = tmp_path / "vault"
    shutil.copytree(VAULT_EXAMPLE, vault)
    settings = _make_settings(tmp_path, vault)
    md_repo = MarkdownRepository(vault)
    st_repo = StateRepository(settings.sqlite_path)
    t0 = datetime(2026, 12, 10, 14, 0, tzinfo=TZ_SP)
    st_repo.record_sent_ritual("briefing", t0.date(), now=t0)

    ch = _fast_channel(fail_next_sends=10)
    current = t0
    orch = ProactiveOrchestrator(
        settings=settings,
        markdown_repo=md_repo,
        state_repo=st_repo,
        channel=ch,
        clock=lambda: current,
    )

    # Tentativa inicial falha -> agenda retry #1 (+30s)
    await orch.run_cycle()
    r1 = st_repo.get_all_retries()[0]
    assert r1["attempt_count"] == 1
    assert int((r1["next_attempt_at"] - t0).total_seconds()) == 30

    # +30s falha -> agenda retry #2 (+120s)
    current = t0 + timedelta(seconds=31)
    await orch.run_cycle()
    r2 = st_repo.get_all_retries()[0]
    assert r2["attempt_count"] == 2
    assert int((r2["next_attempt_at"] - current).total_seconds()) == 120

    # +2min falha -> agenda retry #3 (+600s)
    current = current + timedelta(seconds=121)
    await orch.run_cycle()
    r3 = st_repo.get_all_retries()[0]
    assert r3["attempt_count"] == 3
    assert int((r3["next_attempt_at"] - current).total_seconds()) == 600

    # +10min falha -> esgota 3 tentativas (attempt_count = 4)
    current = current + timedelta(seconds=601)
    await orch.run_cycle()
    assert st_repo.get_all_retries()[0]["attempt_count"] == 4

    # Canal se recupera -> alerta esgotado sai na mensagem consolidada de recuperação (nunca descartado!)
    ch.fail_next_sends = 0
    current = current + timedelta(minutes=1)
    sum_rec = await orch.run_cycle()
    assert sum_rec.alerts_sent == 1
    assert st_repo.has_sent_alert("a1b2c3", "compromisso_60m") is True
    assert st_repo.get_all_retries() == []


@pytest.mark.asyncio
async def test_rnf_des_03_ciclo_lento_pula_sobreposicao_e_registra_log(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """RNF-DES-03: se o ciclo anterior ainda está rodando, nova execução é pulada e registrada em log."""
    vault = tmp_path / "vault"
    shutil.copytree(VAULT_EXAMPLE, vault)
    settings = _make_settings(tmp_path, vault)
    now = datetime(2026, 12, 10, 14, 0, tzinfo=TZ_SP)

    class _SlowChannel(InMemoryChannel):
        async def send_text(self, *args: Any, **kwargs: Any) -> None:
            await asyncio.sleep(0.15)
            await super().send_text(*args, **kwargs)

    ch = _SlowChannel(pacer=ProactivePacer(min_interval_seconds=0.0, max_per_minute=100))
    st_repo = StateRepository(settings.sqlite_path)
    st_repo.record_sent_ritual("briefing", now.date(), now=now)

    orch = ProactiveOrchestrator(
        settings=settings,
        markdown_repo=MarkdownRepository(vault),
        state_repo=st_repo,
        channel=ch,
        clock=lambda: now,
    )

    with caplog.at_level(logging.WARNING, logger="app.proactive.scheduler"):
        s1, s2 = await asyncio.gather(orch.run_cycle(), orch.run_cycle())

    assert (s1.skipped_overlap, s2.skipped_overlap) in {(True, False), (False, True)}
    assert "scheduler_cycle_skipped" in caplog.text
    assert len(ch.sent_messages) == 1


def test_rnf_dis_03_instance_lock_impede_duas_instancias_simultaneas(tmp_path: Path) -> None:
    """RNF-DIS-03: InstanceLock exclusivo garante apenas 1 instância ativa do agendador."""
    lock_path = tmp_path / "scheduler.lock"
    lock1 = InstanceLock(lock_path)
    lock2 = InstanceLock(lock_path)

    assert lock1.acquire() is True
    assert lock2.acquire() is False
    lock1.release()
    assert lock2.acquire() is True
    lock2.release()


@pytest.mark.asyncio
async def test_rnf_dis_07_agenda_corrompida_nao_escreve_e_avisa_imediatamente(
    tmp_path: Path,
) -> None:
    """RNF-DIS-07 (Must): arquivo ilegível não é modificado e dispara aviso imediato no canal."""
    vault = tmp_path / "vault"
    shutil.copytree(VAULT_EXAMPLE, vault)
    corrupt = b"\xff\xfe\x00\x80agenda_ilegivel"
    (vault / "agenda.md").write_bytes(corrupt)

    settings = _make_settings(tmp_path, vault)
    ch = _fast_channel()
    orch = ProactiveOrchestrator(
        settings=settings,
        markdown_repo=MarkdownRepository(vault),
        state_repo=StateRepository(settings.sqlite_path),
        channel=ch,
        clock=lambda: datetime(2026, 12, 10, 10, 0, tzinfo=TZ_SP),
    )

    summary = await orch.run_cycle()
    assert summary.agenda_corrupted is True
    assert (vault / "agenda.md").read_bytes() == corrupt
    assert len(ch.sent_messages) == 1
    assert "agenda.md" in ch.sent_messages[0]["text"].lower()


@pytest.mark.asyncio
async def test_rf_rit_04_briefing_perdido_unificado_com_recuperacao_em_uma_mensagem(
    tmp_path: Path,
) -> None:
    """RF-RIT-04: volta de queda após horário do briefing e antes do check-in unifica briefing + catch-up."""
    vault = tmp_path / "vault"
    shutil.copytree(VAULT_EXAMPLE, vault)
    settings = _make_settings(tmp_path, vault)
    st_repo = StateRepository(settings.sqlite_path)
    # Último tick antes da queda: 08:00 (briefing é 08:30); volta às 11:00
    st_repo.set_last_scheduler_tick(datetime(2026, 12, 10, 8, 0, tzinfo=TZ_SP))

    ch = _fast_channel()
    orch = ProactiveOrchestrator(
        settings=settings,
        markdown_repo=MarkdownRepository(vault),
        state_repo=st_repo,
        channel=ch,
        clock=lambda: datetime(2026, 12, 10, 11, 0, tzinfo=TZ_SP),
    )

    summary = await orch.run_cycle()
    assert summary.ritual_sent == "briefing"
    assert len(ch.sent_messages) == 1
    assert "Briefing" in ch.sent_messages[0]["text"]


@pytest.mark.asyncio
async def test_rnf_cus_02_24h_checagem_zero_chamadas_ia_e_logs_sem_pii(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """RNF-CUS-02 + RNF-OBS-01 + RNF-SEG-08: 24h de checagem faz 0 chamadas de IA e loga sem PII."""
    vault = tmp_path / "vault"
    shutil.copytree(VAULT_EXAMPLE, vault)
    settings = _make_settings(tmp_path, vault)
    ai_calls = 0

    class _CountingBrain:
        async def polish_ritual_text(self, text: str, *, ritual_type: str) -> str:
            nonlocal ai_calls
            ai_calls += 1
            return text

    current = datetime(2026, 12, 10, 0, 0, tzinfo=TZ_SP)
    ch = _fast_channel()
    orch = ProactiveOrchestrator(
        settings=settings,
        markdown_repo=MarkdownRepository(vault),
        state_repo=StateRepository(settings.sqlite_path),
        channel=ch,
        brain=_CountingBrain(),  # type: ignore[arg-type]
        clock=lambda: current,
    )

    with caplog.at_level(logging.INFO, logger="app"):
        for step in range(96):  # 24h em passos de 15 min
            current = datetime(2026, 12, 10, 0, 0, tzinfo=TZ_SP) + timedelta(minutes=15 * step)
            await orch.run_cycle()

    assert ai_calls == 0
    # 1 briefing + 2 avisos do Dentista (14:00 e 14:45) + 1 check-in (21:00) = 4 mensagens
    assert len(ch.sent_messages) >= 4
    assert "R$ 119,90" not in caplog.text
    assert "Consulta Dentista" not in caplog.text


@pytest.mark.asyncio
async def test_rnf_can_02_20_alertas_simultaneos_consolidados_sem_rajada(tmp_path: Path) -> None:
    """RNF-CAN-02: 20 alertas vencendo ao mesmo tempo são consolidados sem rajada."""
    vault = tmp_path / "vault"
    vault.mkdir()
    shutil.copy(VAULT_EXAMPLE / "perfil.md", vault / "perfil.md")
    lines = ["# Agenda", ""] + [
        f"- [ ] Compromisso {i:02d} | 2026-12-10 15:00 | compromisso ^r{i:05d}"
        for i in range(20)
    ]
    (vault / "agenda.md").write_text("\n".join(lines) + "\n", encoding="utf-8")

    settings = _make_settings(tmp_path, vault)
    now = datetime(2026, 12, 10, 14, 0, tzinfo=TZ_SP)
    st_repo = StateRepository(settings.sqlite_path)
    st_repo.record_sent_ritual("briefing", now.date(), now=now)

    ch = _fast_channel()
    orch = ProactiveOrchestrator(
        settings=settings,
        markdown_repo=MarkdownRepository(vault),
        state_repo=st_repo,
        channel=ch,
        clock=lambda: now,
    )
    await orch.run_cycle()
    assert len(ch.sent_messages) == 1
    assert len(ch.sent_messages[0]["text"]) <= 1200


@pytest.mark.asyncio
async def test_scheduler_marca_nao_confirmado_e_faz_retry_de_briefing(tmp_path: Path) -> None:
    """Cobre marcação de não confirmado após 2 tentativas e retry de briefing quando canal falha."""
    vault = tmp_path / "vault"
    shutil.copytree(VAULT_EXAMPLE, vault)
    settings = _make_settings(tmp_path, vault)
    md_repo = MarkdownRepository(vault)
    st_repo = StateRepository(settings.sqlite_path)

    # 1. Briefing às 08:30 falha no canal -> vai para retry e entrega 31s depois
    t_brief = datetime(2026, 12, 12, 8, 30, tzinfo=TZ_SP)
    ch = _fast_channel(fail_next_sends=1)
    current = t_brief
    orch = ProactiveOrchestrator(
        settings=settings,
        markdown_repo=md_repo,
        state_repo=st_repo,
        channel=ch,
        clock=lambda: current,
    )
    s_fail = await orch.run_cycle()
    assert s_fail.alerts_failed == 1
    assert st_repo.has_sent_ritual("briefing", t_brief.date()) is False

    current = t_brief + timedelta(seconds=31)
    s_ok = await orch.run_cycle()
    assert s_ok.retries_succeeded == 1
    assert st_repo.has_sent_ritual("briefing", t_brief.date()) is True

    # 2. Após boleto_cobranca enviada há 30 min sem resposta -> marca não confirmado
    st_repo.record_sent_alert("d4e5f6", "boleto_dia", now=datetime(2026, 12, 12, 9, 0, tzinfo=TZ_SP))
    st_repo.record_sent_alert("d4e5f6", "boleto_cobranca", now=datetime(2026, 12, 12, 9, 30, tzinfo=TZ_SP))
    current = datetime(2026, 12, 12, 10, 5, tzinfo=TZ_SP)
    s_unconf = await orch.run_cycle()
    assert s_unconf.newly_unconfirmed == 1
    assert "d4e5f6" in st_repo.get_unconfirmed_block_ids()


@pytest.mark.asyncio
async def test_rnf_dis_04_queda_entre_envio_e_registro_reenvia_sem_perder(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """RNF-DIS-04: queda simulada entre send_text e record_sent_alert causa no máx. 1 duplicado e nunca perda."""
    vault = tmp_path / "vault"
    shutil.copytree(VAULT_EXAMPLE, vault)
    settings = _make_settings(tmp_path, vault)
    md_repo = MarkdownRepository(vault)
    st_repo = StateRepository(settings.sqlite_path)
    t0 = datetime(2026, 12, 10, 14, 0, tzinfo=TZ_SP)
    st_repo.record_sent_ritual("briefing", t0.date(), now=t0)

    ch = _fast_channel()
    orch_crash = ProactiveOrchestrator(
        settings=settings,
        markdown_repo=md_repo,
        state_repo=st_repo,
        channel=ch,
        clock=lambda: t0,
    )

    # Simula crash exatamente após envio bem-sucedido, antes de persistir sent_alerts
    def _crash_on_record(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("Simulação de queda kill -9 antes de gravar sent_alerts")

    monkeypatch.setattr(st_repo, "record_sent_alert", _crash_on_record)

    with pytest.raises(RuntimeError, match="kill -9"):
        await orch_crash.run_cycle()

    # Mensagem já foi entregue no canal, mas não foi registrada no SQLite
    assert len(ch.sent_messages) == 1
    assert st_repo.has_sent_alert("a1b2c3", "compromisso_60m") is False

    # Processo reinicia limpo -> reenvia (at-least-once: no máx. 1 duplicado, nunca perdido) e registra
    st_recovered = StateRepository(settings.sqlite_path)
    orch_recovered = ProactiveOrchestrator(
        settings=settings,
        markdown_repo=md_repo,
        state_repo=st_recovered,
        channel=ch,
        clock=lambda: t0 + timedelta(minutes=1),
    )
    sum_rec = await orch_recovered.run_cycle()
    assert sum_rec.alerts_sent == 1
    assert st_recovered.has_sent_alert("a1b2c3", "compromisso_60m") is True
    assert len(ch.sent_messages) == 2

    # Próximo ciclo não reenvia mais
    sum_next = await orch_recovered.run_cycle()
    assert sum_next.alerts_sent == 0
    assert len(ch.sent_messages) == 2
