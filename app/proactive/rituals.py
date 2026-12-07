"""Montagem pura e determinística dos rituais (briefing matinal e check-in noturno).

Atende:
- RF-RIT-01 (briefing na ordem exata, omite vazias, dia livre)
- RF-RIT-02 (check-in noturno com pendentes de hoje + antecipação de amanhã, sem insistência)
- RF-RIT-03 (teto N=5 por seção + "+X outros, quer ver tudo?", uma única pergunta)
- RF-RIT-04 (unificação do briefing perdido com recuperação)
- RF-MET-03 (meta principal; senão ativa com prazo mais próximo; senão omite)
- RF-LEM-09 (boletos atrasados em todo briefing e check-in)
- RF-ITM-14 / RF-INT-01 / RF-PER-03 (avisos de erro de parser, perfil e conflitos de sync)
- RNF-DIS-06 / RNF-USA-01 / RNF-USA-02 (determinístico, <= 1.200 chars, formato seguro)
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta

from app.config import TZ_SP
from app.models import (
    AgendaItem,
    GoalItem,
    GoalStatus,
    ItemStatus,
    ItemType,
    ParseError,
    ParseWarning,
)

MAX_SECTION_ITEMS = 5
MAX_RITUAL_CHARS = 1200

_WEEKDAYS_PT = [
    "segunda",
    "terça",
    "quarta",
    "quinta",
    "sexta",
    "sábado",
    "domingo",
]


def _ensure_sp(now: datetime) -> datetime:
    if now.tzinfo is None:
        return now.replace(tzinfo=TZ_SP)
    return now.astimezone(TZ_SP)


def select_main_goal(goals: list[GoalItem]) -> GoalItem | None:
    """Seleciona a meta principal ou a meta ativa com prazo mais próximo (RF-MET-03)."""
    active = [g for g in goals if g.status == GoalStatus.ATIVA]
    if not active:
        return None
    principals = [g for g in active if g.principal]
    if principals:
        principals.sort(key=lambda g: (g.prazo or date.max, g.title.lower()))
        return principals[0]
    active.sort(key=lambda g: (g.prazo or date.max, g.title.lower()))
    return active[0]


def _cap_section(lines: list[str], limit: int = MAX_SECTION_ITEMS) -> list[str]:
    if len(lines) <= limit:
        return lines
    remaining = len(lines) - limit
    return [*lines[:limit], f"+{remaining} outros, quer ver tudo?"]


def _format_boleto_line(item: AgendaItem, today: date) -> str:
    val = f" · {item.amount}" if item.amount else ""
    if item.due_date is not None and item.due_date < today:
        tag = f"atrasado ({item.due_date.strftime('%d/%m')})"
    elif item.due_date == today:
        hora = f" até {item.due_time.strftime('%H:%M')}" if item.due_time else ""
        tag = f"vence hoje{hora}"
    else:
        tag = "vence amanhã"
    return f"- {item.title}{val} — {tag}"


def _format_compromisso_line(item: AgendaItem) -> str:
    if item.dia_inteiro or item.due_time is None:
        prefix = "Dia inteiro"
    else:
        prefix = item.due_time.strftime("%H:%M")
    loc = f" ({item.local})" if item.local else ""
    return f"- {prefix} · {item.title}{loc}"


def _format_tarefa_line(item: AgendaItem, today: date, unconfirmed_ids: set[str]) -> str:
    tags: list[str] = []
    if item.block_id in unconfirmed_ids:
        tags.append("não confirmado")
    if item.due_date is not None and item.due_date < today:
        tags.append(f"atrasada {item.due_date.strftime('%d/%m')}")
    elif item.due_time is not None:
        tags.append(item.due_time.strftime("%H:%M"))
    if item.is_critical:
        tags.append("crítica")
    suffix = f" ({', '.join(tags)})" if tags else ""
    return f"- {item.title}{suffix}"


def _collect_system_warnings(
    *,
    parse_errors: list[ParseError],
    parse_warnings: list[ParseWarning],
    sync_conflicts: list[str],
    pending_clarifications: list[str],
) -> list[str]:
    notices: list[str] = []
    for err in parse_errors:
        snippet = err.raw_line.strip()
        if len(snippet) > 45:
            snippet = snippet[:44] + "…"
        notices.append(f"- {err.file_name} linha {err.line_number}: não entendi ({snippet})")
    for warn in parse_warnings:
        notices.append(f"- {warn.file_name}: {warn.message}")
    for conflict in sync_conflicts:
        notices.append(f"- Conflito de sync detectado: {conflict} (não sobrescrito)")
    for clar in pending_clarifications:
        notices.append(f"- Pendência: {clar}")
    return notices


def _enforce_char_limit(text: str, limit: int = MAX_RITUAL_CHARS) -> str:
    if len(text) <= limit:
        return text
    suffix = "\n…(resumido; peça 'ver tudo' para lista completa)"
    cut = max(1, limit - len(suffix))
    return text[:cut].rstrip() + suffix


def build_morning_briefing(
    *,
    now: datetime,
    items: list[AgendaItem],
    goals: list[GoalItem],
    unconfirmed_ids: set[str] | None = None,
    parse_errors: list[ParseError] | None = None,
    parse_warnings: list[ParseWarning] | None = None,
    sync_conflicts: list[str] | None = None,
    pending_clarifications: list[str] | None = None,
    recovery_prefix: str | None = None,
    section_limit: int = MAX_SECTION_ITEMS,
) -> str:
    """Monta o briefing matinal determinístico na ordem do RF-RIT-01 (<= 1.200 chars)."""
    now_local = _ensure_sp(now)
    today = now_local.date()
    tomorrow = today + timedelta(days=1)
    unconf = unconfirmed_ids or set()

    pending = [it for it in items if it.status == ItemStatus.PENDENTE]

    compromissos = [
        it
        for it in pending
        if it.item_type == ItemType.COMPROMISSO and it.due_date == today
    ]
    compromissos.sort(
        key=lambda it: (it.due_time is None, it.due_time or time(23, 59), it.title.lower())
    )
    comp_lines = [_format_compromisso_line(it) for it in compromissos]

    boletos = [
        it
        for it in pending
        if it.item_type == ItemType.BOLETO
        and it.due_date is not None
        and it.due_date <= tomorrow
    ]
    boletos.sort(
        key=lambda it: (it.due_date or date.max, it.due_time or time(23, 59), it.title.lower())
    )
    bol_lines = [_format_boleto_line(it, today) for it in boletos]

    comp_today_ids = {it.block_id for it in compromissos}
    tarefas_e_unconf = [
        it
        for it in pending
        if it.block_id not in comp_today_ids
        and (
            (it.item_type == ItemType.TAREFA and it.due_date is not None and it.due_date <= today)
            or (it.block_id in unconf and it.item_type != ItemType.BOLETO)
        )
    ]
    tarefas_e_unconf.sort(
        key=lambda it: (
            it.block_id not in unconf,
            not it.is_critical,
            it.due_date or date.max,
            it.title.lower(),
        )
    )
    tar_lines = [_format_tarefa_line(it, today, unconf) for it in tarefas_e_unconf]

    main_goal = select_main_goal(goals)

    sys_lines = _collect_system_warnings(
        parse_errors=parse_errors or [],
        parse_warnings=parse_warnings or [],
        sync_conflicts=sync_conflicts or [],
        pending_clarifications=pending_clarifications or [],
    )

    weekday = _WEEKDAYS_PT[today.weekday()]
    header = f"☀️ *Bom dia! Briefing de {weekday}, {today.strftime('%d/%m')}:*"
    blocks: list[str] = []
    if recovery_prefix:
        blocks.append(recovery_prefix.strip())
    blocks.append(header)

    has_content = False
    if comp_lines:
        has_content = True
        blocks.append("*Compromissos de hoje:*\n" + "\n".join(_cap_section(comp_lines, section_limit)))

    if bol_lines:
        has_content = True
        blocks.append("*Boletos:*\n" + "\n".join(_cap_section(bol_lines, section_limit)))

    if tar_lines:
        has_content = True
        blocks.append(
            "*Tarefas e não confirmados:*\n" + "\n".join(_cap_section(tar_lines, section_limit))
        )

    if main_goal is not None:
        has_content = True
        extra: list[str] = []
        if main_goal.progresso:
            extra.append(main_goal.progresso)
        if main_goal.prazo:
            extra.append(f"prazo {main_goal.prazo.strftime('%d/%m')}")
        suffix = f" ({', '.join(extra)})" if extra else ""
        blocks.append(f"🎯 *Meta principal:* {main_goal.title}{suffix}")

    if sys_lines:
        has_content = True
        blocks.append("⚠️ *Avisos:*\n" + "\n".join(_cap_section(sys_lines, section_limit)))

    if not has_content:
        blocks.append("Seu dia está livre — nenhum compromisso, boleto ou tarefa pendente para hoje.")
    else:
        blocks.append("Quer ajustar ou concluir algum item agora?")

    return _enforce_char_limit("\n\n".join(blocks), MAX_RITUAL_CHARS)


def build_evening_checkin(
    *,
    now: datetime,
    items: list[AgendaItem],
    parse_errors: list[ParseError] | None = None,
    sync_conflicts: list[str] | None = None,
    section_limit: int = MAX_SECTION_ITEMS,
) -> str:
    """Monta o check-in noturno determinístico (RF-RIT-02, RF-LEM-09, <= 1.200 chars)."""
    now_local = _ensure_sp(now)
    today = now_local.date()
    tomorrow = today + timedelta(days=1)

    pending = [it for it in items if it.status == ItemStatus.PENDENTE]

    today_pending = [
        it
        for it in pending
        if (
            (it.due_date == today)
            or (it.item_type == ItemType.BOLETO and it.due_date is not None and it.due_date < today)
        )
    ]
    today_pending.sort(
        key=lambda it: (
            it.item_type != ItemType.BOLETO,
            it.due_date or date.max,
            it.due_time or time(23, 59),
            it.title.lower(),
        )
    )

    numbered_lines: list[str] = []
    for idx, it in enumerate(today_pending[:section_limit], start=1):
        extra = ""
        if it.item_type == ItemType.BOLETO:
            if it.due_date and it.due_date < today:
                extra = f" (boleto atrasado {it.due_date.strftime('%d/%m')})"
            else:
                extra = " (boleto)"
        elif it.due_time is not None:
            extra = f" ({it.due_time.strftime('%H:%M')})"
        numbered_lines.append(f"{idx}. {it.title}{extra}")
    if len(today_pending) > section_limit:
        numbered_lines.append(f"+{len(today_pending) - section_limit} outros, quer ver tudo?")

    tomorrow_comps = [
        it
        for it in pending
        if it.item_type == ItemType.COMPROMISSO
        and it.due_date == tomorrow
        and it.due_time is not None
    ]
    tomorrow_comps.sort(key=lambda it: (it.due_time or time(23, 59), it.title.lower()))
    first_tomorrow_comp = tomorrow_comps[0] if tomorrow_comps else None

    tomorrow_boletos = [
        it
        for it in pending
        if it.item_type == ItemType.BOLETO and it.due_date == tomorrow
    ]
    tomorrow_boletos.sort(key=lambda it: (it.due_time or time(23, 59), it.title.lower()))

    blocks: list[str] = [f"🌙 *Check-in de {today.strftime('%d/%m')}:*"]

    if numbered_lines:
        blocks.append("*Pendentes de hoje:*\n" + "\n".join(numbered_lines))
    else:
        blocks.append("Nenhum item pendente ficou aberto hoje.")

    tomorrow_lines: list[str] = []
    if first_tomorrow_comp is not None and first_tomorrow_comp.due_time is not None:
        tomorrow_lines.append(
            f"- Primeiro compromisso: {first_tomorrow_comp.due_time.strftime('%H:%M')} · {first_tomorrow_comp.title}"
        )
    for bol in tomorrow_boletos[:section_limit]:
        val = f" ({bol.amount})" if bol.amount else ""
        tomorrow_lines.append(f"- Boleto amanhã: {bol.title}{val}")
    if len(tomorrow_boletos) > section_limit:
        tomorrow_lines.append(f"+{len(tomorrow_boletos) - section_limit} boletos amanhã")

    if tomorrow_lines:
        blocks.append("*Amanhã:*\n" + "\n".join(tomorrow_lines))

    sys_lines = _collect_system_warnings(
        parse_errors=parse_errors or [],
        parse_warnings=[],
        sync_conflicts=sync_conflicts or [],
        pending_clarifications=[],
    )
    if sys_lines:
        blocks.append("⚠️ *Avisos:*\n" + "\n".join(_cap_section(sys_lines, 3)))

    if numbered_lines:
        blocks.append("O que você conseguiu fechar hoje? (ex.: 'fechei 1 e 2' ou 'remarcar 1')")
    else:
        blocks.append("Bom descanso! Se quiser anotar algo para amanhã, é só mandar.")

    return _enforce_char_limit("\n\n".join(blocks), MAX_RITUAL_CHARS)
