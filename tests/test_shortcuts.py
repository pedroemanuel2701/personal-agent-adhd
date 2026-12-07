"""Testes unitários de app/agent/shortcuts.py (Fase 2 — atalhos curtos determinísticos).

Cobre:
- RF-LEM-02 & D-01 (ciência 'ok'/'vi' vs. conclusão 'feito'/'paguei' vs. adiar '30'/'adia 1h'/'às 15h')
- RF-LEM-03 & D-11 (resposta curta ao último alerta, >1 alerta recente ambíguo, alerta > 2h pede confirmação)
- RF-LEM-04 & RF-LEM-10 (adiamento sem mudar data, aviso de silêncio e sugestão neutra no 3º adiamento)
- RF-REC-05 & D-08 (paliativo boleto próximo mês mantendo título/valor, virada de ano e dia 31 -> 28/02)
"""

from __future__ import annotations

import shutil
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest

from app.agent.tools import AgentToolkit
from app.config import TZ_SP
from app.models import ItemStatus
from app.repositories.markdown_repo import MarkdownRepository
from app.repositories.state_repo import StateRepository

pytestmark = pytest.mark.fase2

shortcuts = pytest.importorskip(
    "app.agent.shortcuts",
    reason="Fase 2: app/agent/shortcuts.py ainda não implementado",
)

REPO_ROOT = Path(__file__).resolve().parent.parent
VAULT_EXAMPLE = REPO_ROOT / "vault.example"
FIXED_NOW = datetime(2026, 12, 10, 14, 0, tzinfo=TZ_SP)


def _make_handler(tmp_path: Path, clock_fn=None):
    vault = tmp_path / "vault"
    shutil.copytree(VAULT_EXAMPLE, vault)
    md_repo = MarkdownRepository(vault)
    st_repo = StateRepository(tmp_path / "state.sqlite3")
    clock = clock_fn or (lambda: FIXED_NOW)
    toolkit = AgentToolkit(md_repo, st_repo, clock=clock)
    handler = shortcuts.ShortcutHandler(
        markdown_repo=md_repo,
        state_repo=st_repo,
        toolkit=toolkit,
        clock=clock,
    )
    return handler, md_repo, st_repo


def test_rf_lem_02_parse_shortcut_intent_e_next_month_date() -> None:
    """RF-LEM-02 + D-01 + D-08: parser classifica ciência, conclusão, adiamento e virada de mês."""
    for txt in ("ok", "OK!", "vi", "tô indo", "to indo"):
        parsed = shortcuts.parse_shortcut_intent(txt)
        assert parsed is not None and parsed.action == "ack"

    for txt in ("feito", "paguei", "pronto!"):
        parsed = shortcuts.parse_shortcut_intent(txt)
        assert parsed is not None and parsed.action == "complete"

    p30 = shortcuts.parse_shortcut_intent("30")
    assert p30 is not None and p30.action == "snooze" and p30.minutes == 30

    p1h = shortcuts.parse_shortcut_intent("adia 1h")
    assert p1h is not None and p1h.action == "snooze" and p1h.minutes == 60

    p_at = shortcuts.parse_shortcut_intent("às 15h")
    assert p_at is not None and p_at.action == "snooze" and p_at.until_time == "15:00"

    assert shortcuts.parse_shortcut_intent("Marca dentista sexta às 15h") is None

    # D-08 / RF-REC-05: virada de ano e dia 31 em mês menor
    assert shortcuts.compute_next_month_date(date(2026, 12, 12)) == date(2027, 1, 12)
    assert shortcuts.compute_next_month_date(date(2027, 1, 31)) == date(2027, 2, 28)


@pytest.mark.asyncio
async def test_rf_lem_02_03_ciencia_mantem_pendente_e_feito_conclui_boleto_com_paliativo(
    tmp_path: Path,
) -> None:
    """RF-LEM-02/03 + RF-REC-05: 'ok' só dá ciência; 'paguei' conclui boleto e oferece próximo mês."""
    handler, md_repo, st_repo = _make_handler(tmp_path)

    # Registra último alerta para o boleto Pagar Internet (^d4e5f6 | 2026-12-12 | R$ 119,90)
    st_repo.record_sent_alert("d4e5f6", "boleto_dia", now=FIXED_NOW - timedelta(minutes=5))

    # 1. 'ok' = ciência -> encerra cobrança, mas item continua pendente em agenda.md
    ack_reply = await handler.try_handle("ok")
    assert ack_reply is not None
    assert "pendente" in ack_reply.lower()
    agenda = await md_repo.read_agenda()
    internet = next(it for it in agenda.items if it.block_id == "d4e5f6")
    assert internet.status == ItemStatus.PENDENTE

    # 2. Novo alerta + 'paguei' = conclusão -> marca [x] e pergunta 'Criar o do próximo mês?' (RF-REC-05)
    st_repo.record_sent_alert("d4e5f6", "boleto_dia", now=FIXED_NOW - timedelta(minutes=2))
    done_reply = await handler.try_handle("paguei")
    assert done_reply is not None
    assert "próximo mês" in done_reply.lower()

    agenda_done = await md_repo.read_agenda()
    internet_done = next(it for it in agenda_done.items if it.block_id == "d4e5f6")
    assert internet_done.status == ItemStatus.CONCLUIDO

    # 3. Usuário responde 'sim' -> cria novo boleto com mesmo título/valor para 2027-01-12
    next_month_reply = await handler.try_handle("sim")
    assert next_month_reply is not None
    agenda_next = await md_repo.read_agenda()
    new_boletos = [
        it
        for it in agenda_next.items
        if it.title == "Pagar Internet" and it.status == ItemStatus.PENDENTE
    ]
    assert len(new_boletos) == 1
    assert new_boletos[0].due_date == date(2027, 1, 12)
    assert new_boletos[0].amount == "R$ 119,90"


@pytest.mark.asyncio
async def test_rf_lem_03_multiplos_alertas_ou_alerta_expirado_exigem_confirmacao(
    tmp_path: Path,
) -> None:
    """RF-LEM-03 + D-11: >1 alerta recente sem resposta pede número; alerta > 2h pede confirmação."""
    # Caso A: 2 alertas recentes sem resposta -> pede desambiguação e conclui só após escolher '2'
    handler_a, md_a, st_a = _make_handler(tmp_path / "case_a")
    st_a.record_sent_alert("a1b2c3", "compromisso_15m", now=FIXED_NOW - timedelta(minutes=10))
    st_a.record_sent_alert("d4e5f6", "boleto_dia", now=FIXED_NOW - timedelta(minutes=5))

    reply_amb = await handler_a.try_handle("feito")
    assert reply_amb is not None and "?" in reply_amb
    items_a = (await md_a.read_agenda()).items
    assert all(it.status == ItemStatus.PENDENTE for it in items_a if it.block_id in {"a1b2c3", "d4e5f6"})

    # Escolhe '1' (o mais recente, d4e5f6) -> agora sim conclui
    reply_pick = await handler_a.try_handle("1")
    assert reply_pick is not None
    internet_a = next(it for it in (await md_a.read_agenda()).items if it.block_id == "d4e5f6")
    assert internet_a.status == ItemStatus.CONCLUIDO

    # Caso B: 1 alerta com mais de 2 horas -> pede confirmação antes de agir
    handler_b, md_b, st_b = _make_handler(tmp_path / "case_b")
    st_b.record_sent_alert("d4e5f6", "boleto_dia", now=FIXED_NOW - timedelta(hours=3))

    reply_old = await handler_b.try_handle("feito")
    assert reply_old is not None and "?" in reply_old
    internet_b = next(it for it in (await md_b.read_agenda()).items if it.block_id == "d4e5f6")
    assert internet_b.status == ItemStatus.PENDENTE

    # Recusa ('não') -> mantém pendente
    reply_no = await handler_b.try_handle("não")
    assert reply_no is not None
    internet_b2 = next(it for it in (await md_b.read_agenda()).items if it.block_id == "d4e5f6")
    assert internet_b2.status == ItemStatus.PENDENTE


@pytest.mark.asyncio
async def test_rf_lem_04_10_atalho_adiar_30_e_terceiro_adiamento_neutro(tmp_path: Path) -> None:
    """RF-LEM-04 + RF-LEM-10: '30' adia sem mudar data; 3º adiamento sugere remarcar/cancelar."""
    handler, md_repo, st_repo = _make_handler(tmp_path)

    for i in range(1, 4):
        st_repo.record_sent_alert("a1b2c3", f"alerta_{i}", now=FIXED_NOW - timedelta(minutes=2))
        reply = await handler.try_handle("30")
        assert reply is not None
        if i == 3:
            assert "3 vezes" in reply.lower()
            assert "remarcar" in reply.lower() and "cancelar" in reply.lower()

    # Data original do Dentista (2026-12-10 15:00) permanece intacta
    dentista = next(it for it in (await md_repo.read_agenda()).items if it.block_id == "a1b2c3")
    assert dentista.due_date == date(2026, 12, 10)


@pytest.mark.asyncio
async def test_shortcuts_variacoes_parser_silencio_e_confirmacoes(tmp_path: Path) -> None:
    """Cobre variações de adiamento, recusa de boleto próximo mês, confirmação de expirado e silêncio."""
    assert shortcuts.parse_shortcut_intent("") is None
    assert shortcuts.parse_shortcut_intent("999") is None
    assert shortcuts.parse_shortcut_intent("adia 45").minutes == 45  # type: ignore[union-attr]
    assert shortcuts.parse_shortcut_intent("daqui 20 min").minutes == 20  # type: ignore[union-attr]
    assert shortcuts.parse_shortcut_intent("1h30").minutes == 90  # type: ignore[union-attr]
    assert shortcuts.parse_shortcut_intent("às 25h") is None

    # 1. Recusa criar boleto do próximo mês ('não') e mudança de assunto
    handler, md_repo, st_repo = _make_handler(tmp_path / "recusa")
    st_repo.record_sent_alert("d4e5f6", "boleto_dia", now=FIXED_NOW - timedelta(minutes=2))
    await handler.try_handle("paguei")
    recusa = await handler.try_handle("não")
    assert recusa is not None and "não criei" in recusa.lower()

    # 2. Alerta expirado (>2h) confirmado com 'sim' -> executa conclusão
    h2, md2, st2 = _make_handler(tmp_path / "exp_yes")
    st2.record_sent_alert("a1b2c3", "compromisso_15m", now=FIXED_NOW - timedelta(hours=3))
    ask = await h2.try_handle("feito")
    assert ask is not None and "?" in ask
    confirmed = await h2.try_handle("sim")
    assert confirmed is not None and "concluído" in confirmed.lower()
    dent = next(it for it in (await md2.read_agenda()).items if it.block_id == "a1b2c3")
    assert dent.status == ItemStatus.CONCLUIDO

    # 3. Desambiguação cancelada com 'não' e por nome parcial
    h3, md3, st3 = _make_handler(tmp_path / "disambig_cancel")
    st3.record_sent_alert("a1b2c3", "compromisso_15m", now=FIXED_NOW - timedelta(minutes=10))
    st3.record_sent_alert("d4e5f6", "boleto_dia", now=FIXED_NOW - timedelta(minutes=5))
    await h3.try_handle("ok")
    cancel_reply = await h3.try_handle("não")
    assert cancel_reply is not None and "cancelado" in cancel_reply.lower()

    await h3.try_handle("ok")
    by_name = await h3.try_handle("Dentista")
    assert by_name is not None and "pendente" in by_name.lower()

    # 4. Snooze caindo na janela de silêncio avisa sobre liberação ao fim do silêncio (RF-LEM-04/06)
    night_now = datetime(2026, 12, 10, 22, 45, tzinfo=TZ_SP)
    h4, _, st4 = _make_handler(tmp_path / "quiet_snooze", clock_fn=lambda: night_now)
    st4.record_sent_alert("d4e5f6", "boleto_dia", now=night_now - timedelta(minutes=5))
    quiet_reply = await h4.try_handle("30")
    assert quiet_reply is not None and "silêncio" in quiet_reply.lower()

    # 5. Sem alertas pendentes -> delega à LLM (retorna None)
    h5, _, _ = _make_handler(tmp_path / "no_alerts")
    assert await h5.try_handle("ok") is None
