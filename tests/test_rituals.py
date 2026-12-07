"""Testes unitários de app/proactive/rituals.py (Fase 2 — rituais determinísticos).

Cobre:
- RF-RIT-01 (briefing matinal: ordem exata das 5 seções, omissão de vazias, dia livre)
- RF-RIT-02 (check-in noturno: pendentes hoje, 1º compromisso + boletos de amanhã, não insiste)
- RF-RIT-03 (teto N=5 por seção + '+X outros, quer ver tudo?')
- RF-RIT-04 (unificação do briefing perdido com prefixo de recuperação)
- RF-MET-03 (meta principal; fallback para ativa de prazo mais próximo; omissão sem metas ativas)
- RF-LEM-09 (boleto atrasado visível em todo briefing e check-in)
- RF-INT-01 + RF-ITM-14 (conflitos de sync e linhas inválidas reportados no briefing)
- RNF-DIS-06 (fallback determinístico em AgentBrain.polish_ritual_text quando IA falha)
- RNF-USA-01 / RNF-USA-02 (<= 1.200 chars mesmo com agenda cheia; sem tabelas Markdown ou ##)
"""

from __future__ import annotations

import shutil
from datetime import date, datetime, time
from pathlib import Path
from typing import Any

import pytest

from app.agent.brain import AgentBrain
from app.config import TZ_SP, Settings
from app.models import (
    AgendaItem,
    GoalItem,
    GoalStatus,
    ItemType,
    ParseError,
)
from app.repositories.markdown_repo import MarkdownRepository
from app.repositories.state_repo import StateRepository

pytestmark = pytest.mark.fase2

rituals = pytest.importorskip(
    "app.proactive.rituals",
    reason="Fase 2: app/proactive/rituals.py ainda não implementado",
)

REPO_ROOT = Path(__file__).resolve().parent.parent
VAULT_EXAMPLE = REPO_ROOT / "vault.example"


def test_rf_rit_01_briefing_ordem_das_5_secoes_e_avisos_do_sistema() -> None:
    """RF-RIT-01 + RF-LEM-09 + RF-MET-03 + RF-INT-01 + RF-ITM-14: ordem exata das 5 seções."""
    now = datetime(2026, 12, 10, 8, 30, tzinfo=TZ_SP)
    items = [
        AgendaItem(
            block_id="c00002",
            title="Reunião Tarde",
            item_type=ItemType.COMPROMISSO,
            due_date=date(2026, 12, 10),
            due_time=time(16, 0),
        ),
        AgendaItem(
            block_id="c00001",
            title="Dentista Manhã",
            item_type=ItemType.COMPROMISSO,
            due_date=date(2026, 12, 10),
            due_time=time(10, 0),
        ),
        AgendaItem(
            block_id="b00001",
            title="Boleto Atrasado Luz",
            item_type=ItemType.BOLETO,
            due_date=date(2026, 12, 8),
            amount="R$ 150,00",
        ),
        AgendaItem(
            block_id="b00002",
            title="Boleto Internet Amanhã",
            item_type=ItemType.BOLETO,
            due_date=date(2026, 12, 11),
            amount="R$ 119,90",
        ),
        AgendaItem(
            block_id="t00001",
            title="Enviar relatório",
            item_type=ItemType.TAREFA,
            due_date=date(2026, 12, 10),
        ),
        AgendaItem(
            block_id="t00002",
            title="Item Não Confirmado Ontem",
            item_type=ItemType.TAREFA,
            due_date=date(2026, 12, 9),
        ),
    ]
    goals = [
        GoalItem(
            block_id="g00001",
            title="Entregar Fase 2 do Pharos",
            status=GoalStatus.ATIVA,
            prazo=date(2026, 12, 20),
            principal=True,
        )
    ]
    parse_errors = [
        ParseError(
            file_name="agenda.md",
            line_number=14,
            raw_line="- [ ] linha quebrada",
            reason="Tipo ausente",
        )
    ]

    msg = rituals.build_morning_briefing(
        now=now,
        items=items,
        goals=goals,
        unconfirmed_ids={"t00002"},
        parse_errors=parse_errors,
        sync_conflicts=["agenda.sync-conflict-20261210.md"],
    )

    # Ordem cronológica dentro dos compromissos
    idx_dentista = msg.index("Dentista Manhã")
    idx_reuniao = msg.index("Reunião Tarde")
    assert idx_dentista < idx_reuniao

    # Ordem das 5 seções: compromissos < boletos < tarefas < meta < avisos do sistema
    idx_boleto = msg.index("Boleto Atrasado Luz")
    idx_tarefa = msg.index("Enviar relatório")
    idx_meta = msg.index("Entregar Fase 2 do Pharos")
    idx_aviso = msg.index("linha 14")
    assert idx_reuniao < idx_boleto < idx_tarefa < idx_meta < idx_aviso
    assert "Boleto Internet Amanhã" in msg
    assert "Item Não Confirmado Ontem" in msg
    assert "não confirmado" in msg.lower()
    assert "agenda.sync-conflict-20261210.md" in msg


def test_rf_rit_01_briefing_dia_livre_omite_secoes_vazias() -> None:
    """RF-RIT-01: sem itens, metas ou avisos envia mensagem curta de dia livre."""
    now = datetime(2026, 12, 10, 8, 30, tzinfo=TZ_SP)
    msg = rituals.build_morning_briefing(now=now, items=[], goals=[])
    assert len(msg) <= 300
    assert "livre" in msg.lower()
    assert "*Boletos:*" not in msg
    assert "*Compromissos de hoje:*" not in msg


def test_rf_met_03_selecao_meta_principal_fallback_prazo_e_omissao() -> None:
    """RF-MET-03: escolhe principal; senão ativa com prazo mais próximo; senão None."""
    g_late = GoalItem(
        block_id="g00001",
        title="Meta distante",
        status=GoalStatus.ATIVA,
        prazo=date(2026, 12, 30),
    )
    g_soon = GoalItem(
        block_id="g00002",
        title="Meta mais próxima",
        status=GoalStatus.ATIVA,
        prazo=date(2026, 12, 12),
    )
    g_done = GoalItem(
        block_id="g00003",
        title="Meta concluída",
        status=GoalStatus.CONCLUIDA,
        prazo=date(2026, 12, 11),
        principal=True,
    )

    assert rituals.select_main_goal([g_late, g_soon, g_done]) == g_soon

    g_main = g_late.model_copy(update={"principal": True})
    assert rituals.select_main_goal([g_main, g_soon]) == g_main
    assert rituals.select_main_goal([g_done]) is None


def test_rf_rit_02_checkin_noturno_antecipa_amanha_e_inclui_boleto_atrasado() -> None:
    """RF-RIT-02 + RF-LEM-09: lista pendentes de hoje, boleto atrasado e antecipa 1º compromisso + boleto de amanhã."""
    now = datetime(2026, 12, 10, 21, 0, tzinfo=TZ_SP)
    items = [
        AgendaItem(
            block_id="h00001",
            title="Revisar currículo",
            item_type=ItemType.TAREFA,
            due_date=date(2026, 12, 10),
        ),
        AgendaItem(
            block_id="a00001",
            title="Boleto Água Atrasado",
            item_type=ItemType.BOLETO,
            due_date=date(2026, 12, 7),
        ),
        AgendaItem(
            block_id="m00001",
            title="Pilates Amanhã",
            item_type=ItemType.COMPROMISSO,
            due_date=date(2026, 12, 11),
            due_time=time(7, 30),
        ),
        AgendaItem(
            block_id="m00002",
            title="Reunião Tarde Amanhã",
            item_type=ItemType.COMPROMISSO,
            due_date=date(2026, 12, 11),
            due_time=time(15, 0),
        ),
        AgendaItem(
            block_id="m00003",
            title="Boleto Cartão Amanhã",
            item_type=ItemType.BOLETO,
            due_date=date(2026, 12, 11),
        ),
    ]

    msg = rituals.build_evening_checkin(now=now, items=items)
    assert "Revisar currículo" in msg
    assert "Boleto Água Atrasado" in msg
    assert "Pilates Amanhã" in msg
    assert "07:30" in msg
    assert "Boleto Cartão Amanhã" in msg
    assert "Reunião Tarde Amanhã" not in msg  # antecipa apenas o 1º compromisso


def test_rf_rit_03_rnf_usa_01_02_limite_n5_e_brevidade_em_agenda_cheia() -> None:
    """RF-RIT-03 + RNF-USA-01/02: agenda cheia (30 itens) limita N=5 com '+X outros', <= 1200 chars e sem tabelas."""
    now = datetime(2026, 12, 10, 8, 30, tzinfo=TZ_SP)
    items = [
        AgendaItem(
            block_id=f"c{i:05d}",
            title=f"Compromisso {i:02d}",
            item_type=ItemType.COMPROMISSO,
            due_date=date(2026, 12, 10),
            due_time=time(8 + (i % 12), i % 60),
        )
        for i in range(15)
    ] + [
        AgendaItem(
            block_id=f"t{i:05d}",
            title=f"Tarefa {i:02d}",
            item_type=ItemType.TAREFA,
            due_date=date(2026, 12, 10),
        )
        for i in range(15)
    ]

    briefing = rituals.build_morning_briefing(now=now, items=items, goals=[])
    checkin = rituals.build_evening_checkin(now=now.replace(hour=21), items=items)

    for text in (briefing, checkin):
        assert len(text) <= 1200
        assert "outros" in text.lower()
        assert "| :---" not in text
        assert "##" not in text


def test_rf_rit_04_briefing_unificado_com_prefixo_de_recuperacao() -> None:
    """RF-RIT-04: briefing perdido pode carregar prefixo consolidado de recuperação em 1 mensagem."""
    now = datetime(2026, 12, 10, 10, 30, tzinfo=TZ_SP)
    msg = rituals.build_morning_briefing(
        now=now,
        items=[],
        goals=[],
        recovery_prefix="🔄 *Voltei após 2h. Você perdeu 3 item(ns):*",
    )
    assert msg.startswith("🔄 *Voltei após 2h")
    assert "Briefing" in msg
    assert len(msg) <= 1200


@pytest.mark.asyncio
async def test_rnf_dis_06_polish_ritual_usa_fallback_deterministico_quando_ia_falha(
    tmp_path: Path,
) -> None:
    """RNF-DIS-06: quando use_llm_for_rituals=True e a IA falha, retorna o modelo determinístico intacto."""
    vault = tmp_path / "vault"
    shutil.copytree(VAULT_EXAMPLE, vault)
    settings = Settings(
        _env_file=None,  # type: ignore[call-arg]
        vault_dir=vault,
        data_dir=tmp_path / "data",
        use_llm_for_rituals=True,
        llm_max_retries=0,
    )

    class _FailingClient:
        def __init__(self) -> None:
            self.interactions = self

        def create(self, **kwargs: Any) -> Any:
            raise RuntimeError("Gemini 503 Unavailable")

    async def _no_sleep(_s: float) -> None:
        return None

    brain = AgentBrain(
        settings=settings,
        markdown_repo=MarkdownRepository(vault),
        state_repo=StateRepository(settings.sqlite_path),
        client=_FailingClient(),  # type: ignore[arg-type]
        clock=lambda: datetime(2026, 12, 10, 8, 30, tzinfo=TZ_SP),
        sleep_fn=_no_sleep,
    )
    deterministic = "☀️ *Bom dia!* Compromissos: Dentista 15:00."
    result = await brain.polish_ritual_text(deterministic, ritual_type="briefing")
    assert result == deterministic


def test_rituals_dia_inteiro_avisos_perfil_e_checkin_sem_pendentes() -> None:
    """Cobre compromisso dia inteiro, local, warnings de perfil, pendências e check-in livre."""
    from app.models import ParseWarning

    now = datetime(2026, 12, 10, 8, 30, tzinfo=TZ_SP)
    items = [
        AgendaItem(
            block_id="d00001",
            title="Feriado Local",
            item_type=ItemType.COMPROMISSO,
            due_date=date(2026, 12, 10),
            dia_inteiro=True,
            local="Cidade",
        ),
        AgendaItem(
            block_id="t00009",
            title="Tarefa Crítica Hoje",
            item_type=ItemType.TAREFA,
            due_date=date(2026, 12, 10),
            due_time=time(17, 0),
            critica=True,
        ),
    ]
    brief = rituals.build_morning_briefing(
        now=now,
        items=items,
        goals=[],
        parse_warnings=[ParseWarning(file_name="perfil.md", message="Fallback aplicado")],
        pending_clarifications=["Horário da reunião de sexta"],
    )
    assert "Dia inteiro · Feriado Local (Cidade)" in brief
    assert "crítica" in brief
    assert "Fallback aplicado" in brief
    assert "Horário da reunião de sexta" in brief

    # Check-in noturno sem pendentes de hoje e com >5 boletos amanhã
    many_tomorrow = [
        AgendaItem(
            block_id=f"b{i:05d}",
            title=f"Boleto {i}",
            item_type=ItemType.BOLETO,
            due_date=date(2026, 12, 11),
            amount="R$ 50,00",
        )
        for i in range(7)
    ]
    checkin = rituals.build_evening_checkin(
        now=now.replace(hour=21),
        items=many_tomorrow,
        sync_conflicts=["agenda.sync-conflict-1.md"],
    )
    assert "Nenhum item pendente" in checkin
    assert "+2 boletos amanhã" in checkin
    assert "agenda.sync-conflict-1.md" in checkin
