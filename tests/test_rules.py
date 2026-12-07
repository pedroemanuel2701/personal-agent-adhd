"""Testes unitários de app/proactive/rules.py (Fase 2 — motor proativo determinístico puro).

Cobre:
- RF-LEM-01 (escadas fixas por tipo: compromisso, boleto, tarefa crítica, tarefa comum, dia inteiro)
- RF-ITM-05 (criação tardia sem alertas retroativos)
- RF-LEM-04 (disparo de snooze no horário pedido)
- RF-LEM-05 (teto de 2 tentativas e marcação como 'não confirmado')
- RF-LEM-06 (janela de silêncio, retenção consolidada e exceção ignorar-silencio)
- RF-LEM-08 (catch-up consolidado após queda de 2 h com 10 alertas -> 1 mensagem)
- RF-LEM-09 (boleto atrasado sem cobrança dedicada extra pós-escada)
- RF-RIT-04 / RF-RIT-05 (briefing perdido antes do check-in unificado com recuperação; check-in perdido não envia)
- RNF-USA-01/02 (alerta <= 300 chars, consolidado <= 1200 chars, formato seguro)
- RNF-DES-03 / RNF-ESC-01 (1.000 itens avaliados em < 5 s)
- RNF-MAN-01 / RNF-MAN-02 (módulo puro: sem I/O, sem banco, sem rede, sem datetime.now)
"""

from __future__ import annotations

import ast
import time as time_mod
from datetime import date, datetime, time, timedelta
from pathlib import Path

import pytest

from app.config import TZ_SP
from app.models import AgendaItem, ItemStatus, ItemType, UserProfile

pytestmark = pytest.mark.fase2

rules = pytest.importorskip(
    "app.proactive.rules",
    reason="Fase 2: app/proactive/rules.py ainda não implementado",
)

REPO_ROOT = Path(__file__).resolve().parent.parent


def _default_profile() -> UserProfile:
    return UserProfile(
        acordar=time(7, 30),
        dormir=time(23, 0),
        silencio_inicio=time(23, 0),
        silencio_fim=time(7, 30),
        briefing_matinal=time(8, 30),
        checkin_noturno=time(21, 0),
        aviso_sem_hora=time(9, 0),
    )


def test_rf_lem_01_escada_compromisso_1h_15m_sem_cobranca_e_dia_inteiro() -> None:
    """RF-LEM-01 + D-12: compromisso avisa 1h e 15min antes, sem cobrança; dia inteiro não gera alerta."""
    profile = _default_profile()
    comp = AgendaItem(
        block_id="cmp001",
        title="Consulta Dentista",
        item_type=ItemType.COMPROMISSO,
        due_date=date(2026, 12, 10),
        due_time=time(15, 0),
    )
    all_day = AgendaItem(
        block_id="all001",
        title="Aniversário Mãe",
        item_type=ItemType.COMPROMISSO,
        due_date=date(2026, 12, 10),
        dia_inteiro=True,
    )

    # 14:00 (1h antes): dispara compromisso_60m apenas para compromisso com hora
    d_60 = rules.evaluate_proactive_cycle(
        items=[comp, all_day],
        profile=profile,
        now=datetime(2026, 12, 10, 14, 0, tzinfo=TZ_SP),
        sent_alerts={},
        snoozes={},
        unconfirmed_ids=set(),
        sent_rituals_today={"briefing"},
    )
    assert len(d_60.alerts) == 1
    assert [(r.block_id, r.stage) for r in d_60.alerts[0].records] == [("cmp001", "compromisso_60m")]

    sent = {("cmp001", "compromisso_60m"): (datetime(2026, 12, 10, 14, 0, tzinfo=TZ_SP), None)}

    # 14:45 (15min antes): dispara compromisso_15m
    d_15 = rules.evaluate_proactive_cycle(
        items=[comp, all_day],
        profile=profile,
        now=datetime(2026, 12, 10, 14, 45, tzinfo=TZ_SP),
        sent_alerts=sent,
        snoozes={},
        unconfirmed_ids=set(),
        sent_rituals_today={"briefing"},
    )
    assert len(d_15.alerts) == 1
    assert [(r.block_id, r.stage) for r in d_15.alerts[0].records] == [("cmp001", "compromisso_15m")]

    sent[("cmp001", "compromisso_15m")] = (datetime(2026, 12, 10, 14, 45, tzinfo=TZ_SP), None)

    # 15:30 (após o horário): compromisso NÃO cobra
    d_after = rules.evaluate_proactive_cycle(
        items=[comp, all_day],
        profile=profile,
        now=datetime(2026, 12, 10, 15, 30, tzinfo=TZ_SP),
        sent_alerts=sent,
        snoozes={},
        unconfirmed_ids=set(),
        sent_rituals_today={"briefing"},
    )
    assert d_after.alerts == []


def test_rf_lem_01_02_05_09_escada_boleto_cobranca_ciencia_e_teto() -> None:
    """RF-LEM-01/02/05/09: boleto avisa véspera + dia + 1 cobrança +30m, ciência encerra, esgotado vira não confirmado."""
    profile = _default_profile()
    boleto = AgendaItem(
        block_id="bol001",
        title="Pagar Internet",
        item_type=ItemType.BOLETO,
        due_date=date(2026, 12, 12),
        amount="R$ 119,90",
    )

    # Véspera (11/12 às 09:00 = aviso_sem_hora)
    d_vesp = rules.evaluate_proactive_cycle(
        items=[boleto],
        profile=profile,
        now=datetime(2026, 12, 11, 9, 0, tzinfo=TZ_SP),
        sent_alerts={},
        snoozes={},
        unconfirmed_ids=set(),
        sent_rituals_today={"briefing"},
    )
    assert [(r.block_id, r.stage) for r in d_vesp.alerts[0].records] == [("bol001", "boleto_vespera")]

    sent = {("bol001", "boleto_vespera"): (datetime(2026, 12, 11, 9, 0, tzinfo=TZ_SP), None)}

    # Dia do vencimento (12/12 às 09:00)
    d_dia = rules.evaluate_proactive_cycle(
        items=[boleto],
        profile=profile,
        now=datetime(2026, 12, 12, 9, 0, tzinfo=TZ_SP),
        sent_alerts=sent,
        snoozes={},
        unconfirmed_ids=set(),
        sent_rituals_today={"briefing"},
    )
    assert [(r.block_id, r.stage) for r in d_dia.alerts[0].records] == [("bol001", "boleto_dia")]

    # +30 min (09:30) SEM ciência: dispara 1 cobrança (tentativa 2/2)
    sent_no_ack = {
        **sent,
        ("bol001", "boleto_dia"): (datetime(2026, 12, 12, 9, 0, tzinfo=TZ_SP), None),
    }
    d_cob = rules.evaluate_proactive_cycle(
        items=[boleto],
        profile=profile,
        now=datetime(2026, 12, 12, 9, 30, tzinfo=TZ_SP),
        sent_alerts=sent_no_ack,
        snoozes={},
        unconfirmed_ids=set(),
        sent_rituals_today={"briefing"},
    )
    assert [(r.block_id, r.stage) for r in d_cob.alerts[0].records] == [("bol001", "boleto_cobranca")]

    # Com CIÊNCIA (acknowledged_at preenchido): NÃO dispara cobrança (RF-LEM-02)
    sent_ack = {
        **sent,
        ("bol001", "boleto_dia"): (
            datetime(2026, 12, 12, 9, 0, tzinfo=TZ_SP),
            datetime(2026, 12, 12, 9, 10, tzinfo=TZ_SP),
        ),
    }
    d_ack = rules.evaluate_proactive_cycle(
        items=[boleto],
        profile=profile,
        now=datetime(2026, 12, 12, 9, 30, tzinfo=TZ_SP),
        sent_alerts=sent_ack,
        snoozes={},
        unconfirmed_ids=set(),
        sent_rituals_today={"briefing"},
    )
    assert d_ack.alerts == []

    # Após cobrança enviada + 30 min sem resposta -> para de insistir e marca 'não confirmado' (RF-LEM-05)
    sent_all = {
        **sent_no_ack,
        ("bol001", "boleto_cobranca"): (datetime(2026, 12, 12, 9, 30, tzinfo=TZ_SP), None),
    }
    d_unconf = rules.evaluate_proactive_cycle(
        items=[boleto],
        profile=profile,
        now=datetime(2026, 12, 12, 10, 0, tzinfo=TZ_SP),
        sent_alerts=sent_all,
        snoozes={},
        unconfirmed_ids=set(),
        sent_rituals_today={"briefing"},
    )
    assert d_unconf.alerts == []
    assert "bol001" in d_unconf.newly_unconfirmed

    # Dia seguinte (atrasado — RF-LEM-09): sem cobranças dedicadas extras
    d_late = rules.evaluate_proactive_cycle(
        items=[boleto],
        profile=profile,
        now=datetime(2026, 12, 13, 10, 0, tzinfo=TZ_SP),
        sent_alerts=sent_all,
        snoozes={},
        unconfirmed_ids={"bol001"},
        sent_rituals_today={"briefing"},
    )
    assert d_late.alerts == []

    # D-03: boleto com hora-limite anterior a aviso_sem_hora (08:30 < 09:00) dispara 1h antes (07:30)
    early_boleto = AgendaItem(
        block_id="bol002",
        title="Boleto Matinal",
        item_type=ItemType.BOLETO,
        due_date=date(2026, 12, 12),
        due_time=time(8, 30),
    )
    d_early = rules.evaluate_proactive_cycle(
        items=[early_boleto],
        profile=profile,
        now=datetime(2026, 12, 12, 7, 30, tzinfo=TZ_SP),
        sent_alerts={},
        snoozes={},
        unconfirmed_ids=set(),
        sent_rituals_today=set(),
    )
    assert [(r.block_id, r.stage) for r in d_early.alerts[0].records] == [("bol002", "boleto_dia")]


def test_rf_lem_01_tarefa_critica_vs_comum_e_status_inativos() -> None:
    """RF-LEM-01: tarefa crítica avisa no prazo + 1 cobrança; comum/concluído/cancelado nunca alertam."""
    profile = _default_profile()
    crit = AgendaItem(
        block_id="tar001",
        title="Enviar contrato",
        item_type=ItemType.TAREFA,
        due_date=date(2026, 12, 10),
        due_time=time(11, 0),
        critica=True,
    )
    comum = AgendaItem(
        block_id="tar002",
        title="Arrumar mesa",
        item_type=ItemType.TAREFA,
        due_date=date(2026, 12, 10),
        due_time=time(11, 0),
        critica=False,
    )
    done = crit.model_copy(update={"block_id": "tar003", "status": ItemStatus.CONCLUIDO})
    canceled = crit.model_copy(update={"block_id": "tar004", "status": ItemStatus.CANCELADO})

    d1 = rules.evaluate_proactive_cycle(
        items=[crit, comum, done, canceled],
        profile=profile,
        now=datetime(2026, 12, 10, 11, 0, tzinfo=TZ_SP),
        sent_alerts={},
        snoozes={},
        unconfirmed_ids=set(),
        sent_rituals_today={"briefing"},
    )
    assert len(d1.alerts) == 1
    assert [(r.block_id, r.stage) for r in d1.alerts[0].records] == [
        ("tar001", "tarefa_critica_aviso")
    ]

    d2 = rules.evaluate_proactive_cycle(
        items=[crit],
        profile=profile,
        now=datetime(2026, 12, 10, 11, 30, tzinfo=TZ_SP),
        sent_alerts={("tar001", "tarefa_critica_aviso"): (datetime(2026, 12, 10, 11, 0, tzinfo=TZ_SP), None)},
        snoozes={},
        unconfirmed_ids=set(),
        sent_rituals_today={"briefing"},
    )
    assert len(d2.alerts) == 1
    assert [(r.block_id, r.stage) for r in d2.alerts[0].records] == [
        ("tar001", "tarefa_critica_cobranca")
    ]


def test_rf_itm_05_criacao_tardia_nao_envia_etapa_retroativa() -> None:
    """RF-ITM-05: compromisso criado 20 min antes não envia aviso retroativo de 1h antes."""
    profile = _default_profile()
    late_comp = AgendaItem(
        block_id="lat001",
        title="Call rápida",
        item_type=ItemType.COMPROMISSO,
        due_date=date(2026, 12, 10),
        due_time=time(15, 0),
    )
    created_at = datetime(2026, 12, 10, 14, 40, tzinfo=TZ_SP)

    # Às 14:41: 1h antes (14:00) já passou na criação -> ignorada
    d41 = rules.evaluate_proactive_cycle(
        items=[late_comp],
        profile=profile,
        now=datetime(2026, 12, 10, 14, 41, tzinfo=TZ_SP),
        sent_alerts={},
        snoozes={},
        unconfirmed_ids=set(),
        sent_rituals_today={"briefing"},
        item_created_at={"lat001": created_at},
    )
    assert d41.alerts == []

    # Às 14:45: dispara apenas 15m antes
    d45 = rules.evaluate_proactive_cycle(
        items=[late_comp],
        profile=profile,
        now=datetime(2026, 12, 10, 14, 45, tzinfo=TZ_SP),
        sent_alerts={},
        snoozes={},
        unconfirmed_ids=set(),
        sent_rituals_today={"briefing"},
        item_created_at={"lat001": created_at},
    )
    assert [(r.block_id, r.stage) for r in d45.alerts[0].records] == [("lat001", "compromisso_15m")]


def test_rf_lem_04_06_snooze_janela_de_silencio_liberacao_e_excecao() -> None:
    """RF-LEM-04 + RF-LEM-06: silêncio retém normais, libera consolidados ao fim e respeita exceção."""
    profile = _default_profile()  # silêncio 23:00–07:30
    assert rules.is_in_quiet_hours(datetime(2026, 12, 10, 23, 30, tzinfo=TZ_SP), profile) is True
    assert rules.is_in_quiet_hours(datetime(2026, 12, 11, 7, 29, tzinfo=TZ_SP), profile) is True
    assert rules.is_in_quiet_hours(datetime(2026, 12, 11, 7, 30, tzinfo=TZ_SP), profile) is False

    normal_night = AgendaItem(
        block_id="ngt001",
        title="Reunião madrugada",
        item_type=ItemType.COMPROMISSO,
        due_date=date(2026, 12, 11),
        due_time=time(0, 30),
    )
    urgent_night = AgendaItem(
        block_id="urg001",
        title="Tomar antibiótico",
        item_type=ItemType.COMPROMISSO,
        due_date=date(2026, 12, 11),
        due_time=time(0, 30),
        ignorar_silencio=True,
    )

    # Às 23:30 (silêncio): urgente dispara; normal fica retido
    d_quiet = rules.evaluate_proactive_cycle(
        items=[normal_night, urgent_night],
        profile=profile,
        now=datetime(2026, 12, 10, 23, 30, tzinfo=TZ_SP),
        sent_alerts={},
        snoozes={},
        unconfirmed_ids=set(),
        sent_rituals_today={"briefing", "checkin"},
    )
    assert [r.block_id for a in d_quiet.alerts for r in a.records] == ["urg001"]
    assert d_quiet.suppressed_in_quiet_hours >= 1

    # Ao encerrar silêncio (07:30): retido sai consolidado como QUIET_RELEASE
    d_release = rules.evaluate_proactive_cycle(
        items=[normal_night],
        profile=profile,
        now=datetime(2026, 12, 11, 7, 30, tzinfo=TZ_SP),
        sent_alerts={},
        snoozes={},
        unconfirmed_ids=set(),
        sent_rituals_today=set(),
    )
    assert len(d_release.alerts) == 1
    assert d_release.alerts[0].kind == rules.AlertKind.QUIET_RELEASE
    assert any(r.block_id == "ngt001" for r in d_release.alerts[0].records)

    # Snooze vencido fora do silêncio dispara como AlertKind.SNOOZE com clear_snooze=True
    snoozed_item = AgendaItem(
        block_id="snz001",
        title="Pagar Condomínio",
        item_type=ItemType.BOLETO,
        due_date=date(2026, 12, 12),
    )
    d_snooze = rules.evaluate_proactive_cycle(
        items=[snoozed_item],
        profile=profile,
        now=datetime(2026, 12, 11, 15, 0, tzinfo=TZ_SP),
        sent_alerts={},
        snoozes={"snz001": (datetime(2026, 12, 11, 15, 0, tzinfo=TZ_SP), 1)},
        unconfirmed_ids=set(),
        sent_rituals_today={"briefing"},
    )
    assert any(a.kind == rules.AlertKind.SNOOZE and a.records[0].clear_snooze for a in d_snooze.alerts)


def test_rf_lem_08_queda_2h_com_10_alertas_gera_uma_mensagem_consolidada() -> None:
    """RF-LEM-08 (aceite obrigatório): 2h de queda com 10 alertas vencidos -> 1 mensagem consolidada."""
    profile = _default_profile()
    items = [
        AgendaItem(
            block_id=f"c{i:05d}",
            title=f"Compromisso perdido {i}",
            item_type=ItemType.COMPROMISSO,
            due_date=date(2026, 12, 10),
            due_time=time(11 + (i // 6), (i % 6) * 10),
        )
        for i in range(10)
    ]
    # Item futuro (15:00) não entra no catch-up
    items.append(
        AgendaItem(
            block_id="fut001",
            title="Compromisso futuro",
            item_type=ItemType.COMPROMISSO,
            due_date=date(2026, 12, 10),
            due_time=time(15, 0),
        )
    )

    d = rules.evaluate_proactive_cycle(
        items=items,
        profile=profile,
        now=datetime(2026, 12, 10, 12, 0, tzinfo=TZ_SP),
        sent_alerts={},
        snoozes={},
        unconfirmed_ids=set(),
        sent_rituals_today={"briefing"},
        last_tick=datetime(2026, 12, 10, 10, 0, tzinfo=TZ_SP),
    )

    assert len(d.alerts) == 1
    assert d.alerts[0].kind == rules.AlertKind.RECOVERY
    assert d.missed_downtime_minutes == 120
    covered_ids = {r.block_id for r in d.alerts[0].records}
    assert len(covered_ids) == 10
    assert "fut001" not in covered_ids
    assert len(d.alerts[0].text) <= 1200
    assert "feito" in d.alerts[0].text.lower() and "remarcar" in d.alerts[0].text.lower()


def test_rf_rit_04_05_ritual_perdido_e_horarios_do_perfil() -> None:
    """RF-RIT-04 + RF-RIT-05: briefing perdido antes do check-in unifica; check-in perdido não reenvia."""
    custom_profile = UserProfile(briefing_matinal=time(7, 0), checkin_noturno=time(20, 0))

    # Queda 06:30 -> 10:00 (antes do check-in das 20:00) -> briefing perdido unificado com recuperação
    d_brief = rules.evaluate_proactive_cycle(
        items=[],
        profile=custom_profile,
        now=datetime(2026, 12, 10, 10, 0, tzinfo=TZ_SP),
        sent_alerts={},
        snoozes={},
        unconfirmed_ids=set(),
        sent_rituals_today=set(),
        last_tick=datetime(2026, 12, 10, 6, 30, tzinfo=TZ_SP),
    )
    assert d_brief.due_ritual == "briefing"
    assert d_brief.unify_briefing_with_recovery is True

    # Volta às 20:30 (após o check-in das 20:00) -> nem briefing atrasado nem check-in perdido
    d_late = rules.evaluate_proactive_cycle(
        items=[],
        profile=custom_profile,
        now=datetime(2026, 12, 10, 20, 30, tzinfo=TZ_SP),
        sent_alerts={},
        snoozes={},
        unconfirmed_ids=set(),
        sent_rituals_today=set(),
        last_tick=datetime(2026, 12, 10, 19, 30, tzinfo=TZ_SP),
    )
    assert d_late.due_ritual is None


def test_rnf_usa_01_02_formato_e_tamanho_de_alerta_individual() -> None:
    """RNF-USA-01/02: alerta individual <= 300 chars e sem tabelas/cabeçalhos Markdown."""
    long_item = AgendaItem(
        block_id="fmt001",
        title="Consulta Médica " + "X" * 280,
        item_type=ItemType.COMPROMISSO,
        due_date=date(2026, 12, 10),
        due_time=time(15, 0),
    )
    sched = rules.ScheduledAlert(
        item=long_item,
        stage="compromisso_15m",
        scheduled_at=datetime(2026, 12, 10, 14, 45, tzinfo=TZ_SP),
    )
    msg = rules.format_single_alert(sched)
    assert len(msg) <= 300
    assert "| :---" not in msg
    assert "##" not in msg


def test_rnf_des_03_esc_01_avaliacao_1000_itens_em_menos_de_5_segundos() -> None:
    """RNF-DES-03 + RNF-ESC-01: evaluate_proactive_cycle com 1.000 itens termina em < 5 s."""
    profile = _default_profile()
    now = datetime(2026, 12, 10, 10, 0, tzinfo=TZ_SP)
    items = [
        AgendaItem(
            block_id=f"p{i:05d}",
            title=f"Item sintético {i}",
            item_type=ItemType.BOLETO if i % 3 == 0 else ItemType.COMPROMISSO,
            due_date=date(2026, 12, (i % 28) + 1),
            due_time=time(8 + (i % 12), 0),
        )
        for i in range(1000)
    ]

    t0 = time_mod.perf_counter()
    res = rules.evaluate_proactive_cycle(
        items=items,
        profile=profile,
        now=now,
        sent_alerts={},
        snoozes={},
        unconfirmed_ids=set(),
        sent_rituals_today={"briefing"},
        last_tick=now - timedelta(minutes=1),
    )
    elapsed = time_mod.perf_counter() - t0
    assert elapsed < 5.0
    assert res is not None


def test_rnf_man_01_02_rules_e_modulo_puro_sem_io_nem_relogio() -> None:
    """RNF-MAN-01/02: app/proactive/rules.py não faz I/O, não importa banco/canal/IA nem lê o relógio."""
    rules_path = REPO_ROOT / "app" / "proactive" / "rules.py"
    tree = ast.parse(rules_path.read_text(encoding="utf-8"), filename=str(rules_path))

    forbidden_imports = (
        "os",
        "pathlib",
        "sqlite3",
        "httpx",
        "google",
        "fastapi",
        "apscheduler",
        "app.repositories",
        "app.adapters",
        "app.agent",
        "app.api",
    )
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert not alias.name.startswith(forbidden_imports), (
                    f"rules.py deve ser puro — import proibido: {alias.name}"
                )
        elif isinstance(node, ast.ImportFrom) and node.module:
            assert not node.module.startswith(forbidden_imports), (
                f"rules.py deve ser puro — import proibido: {node.module}"
            )
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            owner = node.func.value.id if isinstance(node.func.value, ast.Name) else ""
            assert f"{owner}.{node.func.attr}" not in {"datetime.now", "date.today", "time.time"}


def test_rf_lem_06_silencio_diurno_desabilitado_e_last_completed_quiet_window() -> None:
    """RF-LEM-06: cobre janela de silêncio diurna (start < end), desabilitada (start == end) e janela anterior."""
    daytime = UserProfile(silencio_inicio=time(13, 0), silencio_fim=time(15, 0))
    assert rules.is_in_quiet_hours(datetime(2026, 12, 10, 14, 0, tzinfo=TZ_SP), daytime) is True
    assert rules.is_in_quiet_hours(datetime(2026, 12, 10, 15, 0, tzinfo=TZ_SP), daytime) is False

    # Antes das 15:00 -> janela encerrada mais recente foi a de ontem (09/12 13:00–15:00)
    win_morning = rules.last_completed_quiet_window(
        datetime(2026, 12, 10, 10, 0, tzinfo=TZ_SP), daytime
    )
    assert win_morning == (
        datetime(2026, 12, 9, 13, 0, tzinfo=TZ_SP),
        datetime(2026, 12, 9, 15, 0, tzinfo=TZ_SP),
    )

    # Às 15:05 -> janela encerrada mais recente foi a de hoje (10/12 13:00–15:00)
    win_afternoon = rules.last_completed_quiet_window(
        datetime(2026, 12, 10, 15, 5, tzinfo=TZ_SP), daytime
    )
    assert win_afternoon == (
        datetime(2026, 12, 10, 13, 0, tzinfo=TZ_SP),
        datetime(2026, 12, 10, 15, 0, tzinfo=TZ_SP),
    )

    # Janela desabilitada (start == end)
    disabled = UserProfile(silencio_inicio=time(22, 0), silencio_fim=time(22, 0))
    assert rules.is_in_quiet_hours(datetime(2026, 12, 10, 22, 0, tzinfo=TZ_SP), disabled) is False
    assert (
        rules.last_completed_quiet_window(datetime(2026, 12, 10, 22, 0, tzinfo=TZ_SP), disabled)
        is None
    )
