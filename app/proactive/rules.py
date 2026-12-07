"""Motor proativo determinístico puro do Pharos (zero I/O, relógio `now` injetável).

Implementa:
- Escada fixa de alertas por tipo (RF-LEM-01, D-03, D-12)
- Criação tardia sem envio retroativo (RF-ITM-05)
- Teto de 2 tentativas + marcação "não confirmado" (RF-LEM-05)
- Ciência encerrando cobrança (RF-LEM-02) e adiamento ativo (RF-LEM-04)
- Janela de silêncio + exceção `ignorar-silencio` + liberação consolidada (RF-LEM-06)
- Recuperação consolidada pós-queda (RF-LEM-08)
- Boletos atrasados sem cobrança dedicada extra (RF-LEM-09)
- Custo zero de IA e zero chamadas diretas ao relógio (RNF-CUS-02, RNF-MAN-01/02)
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from enum import StrEnum

from app.config import TZ_SP
from app.models import AgendaItem, ItemStatus, ItemType, UserProfile

# Escada fixa da Fase 2 (centralizada em constantes — ARCHITECTURE.md §6.1)
ALERT_LADDERS: dict[str, object] = {
    "compromisso_pre_minutes": (60, 15),
    "cobranca_delay_minutes": 30,
    "unconfirmed_after_cobranca_minutes": 30,
    "max_attempts": 2,
    "normal_window_minutes": 15,
    "downtime_threshold_minutes": 10,
    "max_alert_chars": 300,
    "max_consolidated_chars": 1200,
    "boleto_early_due_offset_minutes": 60,
}

_URGENCY_ORDER: dict[tuple[ItemType, bool], int] = {
    (ItemType.BOLETO, True): 0,
    (ItemType.TAREFA, True): 1,
    (ItemType.COMPROMISSO, False): 2,
    (ItemType.COMPROMISSO, True): 2,
    (ItemType.TAREFA, False): 3,
}


class AlertKind(StrEnum):
    INDIVIDUAL = "individual"
    SNOOZE = "snooze"
    RECOVERY = "recovery"
    QUIET_RELEASE = "quiet_release"


@dataclass(frozen=True)
class ScheduledAlert:
    """Uma etapa concreta de alerta para um item da agenda."""

    item: AgendaItem
    stage: str
    scheduled_at: datetime
    is_followup: bool = False
    is_snooze: bool = False


@dataclass(frozen=True)
class AlertRecordRef:
    """Referência de registro pós-envio (`enviar -> registrar`, RF-LEM-07)."""

    block_id: str
    stage: str
    clear_snooze: bool = False


@dataclass(frozen=True)
class OutgoingAlert:
    """Mensagem proativa pronta para envio pelo canal, com trilha de registro."""

    kind: AlertKind
    text: str
    records: tuple[AlertRecordRef, ...]
    correlation_id: str


@dataclass(frozen=True)
class CycleDecision:
    """Decisão completa e pura de um ciclo do motor proativo."""

    alerts: list[OutgoingAlert] = field(default_factory=list)
    newly_unconfirmed: list[str] = field(default_factory=list)
    due_ritual: str | None = None
    unify_briefing_with_recovery: bool = False
    missed_downtime_minutes: int = 0
    suppressed_in_quiet_hours: int = 0


def _ensure_sp(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=TZ_SP)
    return dt.astimezone(TZ_SP)


def is_in_quiet_hours(dt: datetime, profile: UserProfile) -> bool:
    """Retorna True se `dt` cai dentro da janela de silêncio [silencio_inicio, silencio_fim)."""
    local = _ensure_sp(dt)
    start = profile.silencio_inicio
    end = profile.silencio_fim
    t = local.time()
    if start == end:
        return False
    if start < end:
        return start <= t < end
    return t >= start or t < end


def last_completed_quiet_window(
    now: datetime,
    profile: UserProfile,
) -> tuple[datetime, datetime] | None:
    """Retorna (inicio, fim) da janela de silêncio mais recente já encerrada até `now`."""
    local = _ensure_sp(now)
    start = profile.silencio_inicio
    end = profile.silencio_fim
    if start == end or is_in_quiet_hours(local, profile):
        return None

    today = local.date()
    if start < end:
        end_dt = datetime.combine(today, end, tzinfo=TZ_SP)
        if local < end_dt:
            end_dt = datetime.combine(today - timedelta(days=1), end, tzinfo=TZ_SP)
        start_dt = datetime.combine(end_dt.date(), start, tzinfo=TZ_SP)
        return start_dt, end_dt

    end_dt = datetime.combine(today, end, tzinfo=TZ_SP)
    start_dt = datetime.combine(today - timedelta(days=1), start, tzinfo=TZ_SP)
    return start_dt, end_dt


def _boleto_due_day_alert_time(item: AgendaItem, profile: UserProfile) -> time:
    """Regra D-03: aviso_sem_hora (09:00) ou 1h antes se a hora-limite for anterior a 09:00."""
    default_t = profile.aviso_sem_hora
    if item.due_time is None or item.due_time > default_t:
        return default_t
    anchor = datetime.combine(date(2000, 1, 2), item.due_time, tzinfo=TZ_SP)
    earlier = anchor - timedelta(minutes=int(ALERT_LADDERS["boleto_early_due_offset_minutes"]))
    if earlier.date() < date(2000, 1, 2):
        return time(0, 0)
    return earlier.time()


def _urgency_sort_key(alert: ScheduledAlert) -> tuple[int, datetime, str]:
    rank = _URGENCY_ORDER.get((alert.item.item_type, alert.item.is_critical), 4)
    due = alert.item.due_datetime(TZ_SP)
    if due is None and alert.item.due_date is not None:
        due = datetime.combine(alert.item.due_date, time(23, 59), tzinfo=TZ_SP)
    if due is None:
        due = alert.scheduled_at
    return (rank, due, alert.item.title.lower())


def _truncate_clean(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[: max(1, limit - 1)].rstrip() + "…"


def format_single_alert(alert: ScheduledAlert) -> str:
    """Formata alerta individual respeitando <= 300 chars e formato compatível (RNF-USA-01/02)."""
    item = alert.item
    max_chars = int(ALERT_LADDERS["max_alert_chars"])

    if alert.is_snooze:
        header = f"⏰ *Lembrete adiado:* {item.title}"
        tail = "Responda *feito*, *ok* ou minutos para adiar."
    elif item.item_type == ItemType.COMPROMISSO:
        hora = item.due_time.strftime("%H:%M") if item.due_time else ""
        if alert.stage == "compromisso_60m":
            header = f"📅 *Em 1 hora ({hora}):* {item.title}"
        elif alert.stage == "compromisso_15m":
            header = f"⏰ *Em 15 min ({hora}):* {item.title}"
        else:
            header = f"📅 *Compromisso ({hora}):* {item.title}"
        if item.local:
            header += f" — {item.local}"
        tail = "Responda *ok* se viu ou *30* para adiar."
    elif item.item_type == ItemType.BOLETO:
        valor = f" ({item.amount})" if item.amount else ""
        if alert.stage == "boleto_vespera":
            header = f"💳 *Boleto vence amanhã:* {item.title}{valor}"
            tail = "Responda *ok*, *paguei* ou minutos para adiar."
        elif alert.stage == "boleto_cobranca":
            header = f"🔔 *Lembrete (2/2) — boleto hoje:* {item.title}{valor}"
            tail = "Responda *paguei*, *ok* ou *30* para adiar."
        else:
            limite = f" até {item.due_time.strftime('%H:%M')}" if item.due_time else ""
            header = f"💳 *Boleto vence hoje{limite}:* {item.title}{valor}"
            tail = "Responda *paguei*, *ok* ou *30* para adiar."
    else:
        if alert.stage == "tarefa_critica_cobranca":
            header = f"🔔 *Lembrete (2/2) — tarefa crítica:* {item.title}"
        else:
            hora = f" ({item.due_time.strftime('%H:%M')})" if item.due_time else ""
            header = f"⚡ *Tarefa crítica{hora}:* {item.title}"
        tail = "Responda *feito*, *ok* ou *30* para adiar."

    return _truncate_clean(f"{header}\n{tail}", max_chars)


def format_consolidated_alert(
    alerts: list[ScheduledAlert],
    *,
    kind: AlertKind,
    downtime_minutes: int = 0,
    extra_retry_summaries: list[str] | None = None,
) -> str:
    """Formata mensagem única consolidada (recuperação pós-queda ou saída do silêncio)."""
    max_chars = int(ALERT_LADDERS["max_consolidated_chars"])

    by_item: dict[str, ScheduledAlert] = {}
    for alert in sorted(alerts, key=_urgency_sort_key):
        bid = alert.item.block_id
        if bid not in by_item or alert.scheduled_at > by_item[bid].scheduled_at:
            by_item[bid] = alert

    ordered = sorted(by_item.values(), key=_urgency_sort_key)
    total_items = len(ordered) + len(extra_retry_summaries or [])

    if kind == AlertKind.QUIET_RELEASE:
        title_line = f"🌅 *Avisos retidos no silêncio ({total_items}):*"
    else:
        if downtime_minutes >= 60:
            hours = downtime_minutes // 60
            mins = downtime_minutes % 60
            period = f"{hours}h{mins:02d}" if mins else f"{hours}h"
        elif downtime_minutes > 0:
            period = f"{downtime_minutes} min"
        else:
            period = "indisponibilidade"
        title_line = f"🔄 *Voltei após {period}. Você perdeu {total_items} item(ns):*"

    lines: list[str] = [title_line]
    shown = 0
    max_shown = 8
    for idx, alert in enumerate(ordered[:max_shown], start=1):
        item = alert.item
        tag = item.item_type.value
        when = ""
        if item.due_time is not None:
            when = f" ({item.due_time.strftime('%H:%M')})"
        elif item.due_date is not None:
            when = f" ({item.due_date.strftime('%d/%m')})"
        val = f" · {item.amount}" if item.amount else ""
        lines.append(f"{idx}. *{item.title}*{when}{val} [{tag}]")
        shown += 1

    for summary in (extra_retry_summaries or []):
        if shown >= max_shown:
            break
        shown += 1
        lines.append(f"{shown}. {summary}")

    remaining = total_items - shown
    if remaining > 0:
        lines.append(f"+{remaining} outros, quer ver tudo?")

    lines.append("Para qualquer item, diga *feito* ou *remarcar* com o nome.")
    return _truncate_clean("\n".join(lines), max_chars)


def _compute_base_stages(
    item: AgendaItem,
    profile: UserProfile,
    sent_alerts: dict[tuple[str, str], tuple[datetime, datetime | None]],
) -> list[ScheduledAlert]:
    if item.status != ItemStatus.PENDENTE or item.due_date is None:
        return []

    cobranca_delay = timedelta(minutes=int(ALERT_LADDERS["cobranca_delay_minutes"]))
    stages: list[ScheduledAlert] = []

    if item.item_type == ItemType.COMPROMISSO:
        if item.dia_inteiro or item.due_time is None:
            return []
        due_dt = datetime.combine(item.due_date, item.due_time, tzinfo=TZ_SP)
        for pre_min in ALERT_LADDERS["compromisso_pre_minutes"]:  # type: ignore[attr-defined]
            stages.append(
                ScheduledAlert(
                    item=item,
                    stage=f"compromisso_{pre_min}m",
                    scheduled_at=due_dt - timedelta(minutes=int(pre_min)),
                )
            )
        return stages

    if item.item_type == ItemType.BOLETO:
        vespera_dt = datetime.combine(
            item.due_date - timedelta(days=1),
            profile.aviso_sem_hora,
            tzinfo=TZ_SP,
        )
        stages.append(ScheduledAlert(item=item, stage="boleto_vespera", scheduled_at=vespera_dt))

        due_day_time = _boleto_due_day_alert_time(item, profile)
        dia_dt = datetime.combine(item.due_date, due_day_time, tzinfo=TZ_SP)
        stages.append(ScheduledAlert(item=item, stage="boleto_dia", scheduled_at=dia_dt))

        dia_sent = sent_alerts.get((item.block_id, "boleto_dia"))
        if dia_sent is not None:
            sent_at, ack_at = dia_sent
            if ack_at is None:
                stages.append(
                    ScheduledAlert(
                        item=item,
                        stage="boleto_cobranca",
                        scheduled_at=sent_at + cobranca_delay,
                        is_followup=True,
                    )
                )
        return stages

    if item.item_type == ItemType.TAREFA and item.is_critical:
        target_time = item.due_time or profile.aviso_sem_hora
        aviso_dt = datetime.combine(item.due_date, target_time, tzinfo=TZ_SP)
        stages.append(
            ScheduledAlert(item=item, stage="tarefa_critica_aviso", scheduled_at=aviso_dt)
        )

        aviso_sent = sent_alerts.get((item.block_id, "tarefa_critica_aviso"))
        if aviso_sent is not None:
            sent_at, ack_at = aviso_sent
            if ack_at is None:
                stages.append(
                    ScheduledAlert(
                        item=item,
                        stage="tarefa_critica_cobranca",
                        scheduled_at=sent_at + cobranca_delay,
                        is_followup=True,
                    )
                )
        return stages

    return []


def _find_newly_unconfirmed(
    items: list[AgendaItem],
    now: datetime,
    sent_alerts: dict[tuple[str, str], tuple[datetime, datetime | None]],
    already_unconfirmed: set[str],
) -> list[str]:
    wait = timedelta(minutes=int(ALERT_LADDERS["unconfirmed_after_cobranca_minutes"]))
    newly: list[str] = []
    for item in items:
        if item.status != ItemStatus.PENDENTE or item.block_id in already_unconfirmed:
            continue
        cobranca_stage: str | None = None
        if item.item_type == ItemType.BOLETO:
            cobranca_stage = "boleto_cobranca"
        elif item.item_type == ItemType.TAREFA and item.is_critical:
            cobranca_stage = "tarefa_critica_cobranca"

        if cobranca_stage is None:
            continue
        sent_info = sent_alerts.get((item.block_id, cobranca_stage))
        if sent_info is None:
            continue
        sent_at, ack_at = sent_info
        if ack_at is None and now >= sent_at + wait:
            newly.append(item.block_id)
    return newly


def _decide_due_ritual(
    *,
    now: datetime,
    profile: UserProfile,
    sent_rituals_today: set[str],
    is_downtime_recovery: bool,
    last_tick: datetime | None,
) -> tuple[str | None, bool]:
    today = now.date()
    briefing_dt = datetime.combine(today, profile.briefing_matinal, tzinfo=TZ_SP)
    checkin_dt = datetime.combine(today, profile.checkin_noturno, tzinfo=TZ_SP)
    normal_window = timedelta(minutes=int(ALERT_LADDERS["normal_window_minutes"]))

    if "checkin" not in sent_rituals_today:
        if checkin_dt <= now <= checkin_dt + normal_window and not is_in_quiet_hours(now, profile):
            return "checkin", False

    if "briefing" not in sent_rituals_today and not is_in_quiet_hours(now, profile):
        if briefing_dt <= now <= briefing_dt + normal_window:
            return "briefing", False
        if (
            is_downtime_recovery
            and last_tick is not None
            and last_tick < briefing_dt < now < checkin_dt
        ):
            return "briefing", True

    return None, False


def evaluate_proactive_cycle(
    *,
    items: list[AgendaItem],
    profile: UserProfile,
    now: datetime,
    sent_alerts: dict[tuple[str, str], tuple[datetime, datetime | None]],
    snoozes: dict[str, tuple[datetime, int]],
    unconfirmed_ids: set[str],
    sent_rituals_today: set[str],
    last_tick: datetime | None = None,
    item_created_at: dict[str, datetime] | None = None,
    exhausted_retry_summaries: list[str] | None = None,
) -> CycleDecision:
    """Avalia de forma pura o que deve ser enviado ou atualizado neste ciclo (RNF-MAN-01/02)."""
    now_local = _ensure_sp(now)
    last_tick_local = _ensure_sp(last_tick) if last_tick is not None else None
    created_map = item_created_at or {}

    normal_window = timedelta(minutes=int(ALERT_LADDERS["normal_window_minutes"]))
    downtime_threshold = timedelta(minutes=int(ALERT_LADDERS["downtime_threshold_minutes"]))

    downtime_delta = (now_local - last_tick_local) if last_tick_local is not None else timedelta(0)
    is_downtime_recovery = last_tick_local is not None and downtime_delta > downtime_threshold
    downtime_minutes = int(downtime_delta.total_seconds() // 60) if is_downtime_recovery else 0

    in_quiet_now = is_in_quiet_hours(now_local, profile)
    recent_quiet_window = last_completed_quiet_window(now_local, profile)

    if is_downtime_recovery and last_tick_local is not None:
        window_start = last_tick_local
    elif last_tick_local is not None:
        window_start = min(last_tick_local, now_local - normal_window)
    else:
        window_start = now_local - normal_window

    newly_unconfirmed = _find_newly_unconfirmed(items, now_local, sent_alerts, unconfirmed_ids)

    normal_due: list[ScheduledAlert] = []
    recovery_due: list[ScheduledAlert] = []
    quiet_release_due: list[ScheduledAlert] = []
    suppressed_count = 0

    for item in items:
        if item.status != ItemStatus.PENDENTE:
            continue

        snooze_info = snoozes.get(item.block_id)
        if snooze_info is not None:
            snooze_until, _ = snooze_info
            snooze_until_local = _ensure_sp(snooze_until)
            if now_local < snooze_until_local:
                continue
            snooze_stage = f"snooze_{snooze_until_local.strftime('%Y%m%d%H%M')}"
            if (item.block_id, snooze_stage) not in sent_alerts:
                s_alert = ScheduledAlert(
                    item=item,
                    stage=snooze_stage,
                    scheduled_at=snooze_until_local,
                    is_snooze=True,
                )
                if in_quiet_now and not item.ignorar_silencio:
                    suppressed_count += 1
                elif (
                    recent_quiet_window is not None
                    and not item.ignorar_silencio
                    and recent_quiet_window[0] <= snooze_until_local < recent_quiet_window[1]
                ):
                    quiet_release_due.append(s_alert)
                elif is_downtime_recovery and snooze_until_local <= now_local - normal_window:
                    recovery_due.append(s_alert)
                else:
                    normal_due.append(s_alert)

        item_created = created_map.get(item.block_id)
        item_created_local = _ensure_sp(item_created) if item_created is not None else None

        for stage_alert in _compute_base_stages(item, profile, sent_alerts):
            if (item.block_id, stage_alert.stage) in sent_alerts:
                continue
            if stage_alert.scheduled_at > now_local:
                continue

            if item_created_local is not None and stage_alert.scheduled_at < item_created_local:
                continue

            if in_quiet_now and not item.ignorar_silencio:
                if stage_alert.scheduled_at >= window_start:
                    suppressed_count += 1
                continue

            if (
                recent_quiet_window is not None
                and not item.ignorar_silencio
                and recent_quiet_window[0] <= stage_alert.scheduled_at < recent_quiet_window[1]
            ):
                quiet_release_due.append(stage_alert)
                continue

            if stage_alert.scheduled_at < window_start:
                continue

            if is_downtime_recovery:
                recovery_due.append(stage_alert)
            else:
                normal_due.append(stage_alert)

    outgoing: list[OutgoingAlert] = []
    extra_retries = list(exhausted_retry_summaries or [])

    if recovery_due or extra_retries:
        if not in_quiet_now:
            if len(recovery_due) == 1 and not extra_retries and downtime_minutes < 15:
                single = recovery_due[0]
                outgoing.append(
                    OutgoingAlert(
                        kind=AlertKind.SNOOZE if single.is_snooze else AlertKind.INDIVIDUAL,
                        text=format_single_alert(single),
                        records=(
                            AlertRecordRef(
                                block_id=single.item.block_id,
                                stage=single.stage,
                                clear_snooze=single.is_snooze,
                            ),
                        ),
                        correlation_id=f"alert:{single.item.block_id}:{single.stage}",
                    )
                )
            else:
                records = tuple(
                    AlertRecordRef(
                        block_id=a.item.block_id,
                        stage=a.stage,
                        clear_snooze=a.is_snooze,
                    )
                    for a in recovery_due
                )
                outgoing.append(
                    OutgoingAlert(
                        kind=AlertKind.RECOVERY,
                        text=format_consolidated_alert(
                            recovery_due,
                            kind=AlertKind.RECOVERY,
                            downtime_minutes=downtime_minutes,
                            extra_retry_summaries=extra_retries,
                        ),
                        records=records,
                        correlation_id=f"recovery:{now_local.strftime('%Y%m%d%H%M')}",
                    )
                )

    if quiet_release_due:
        records = tuple(
            AlertRecordRef(
                block_id=a.item.block_id,
                stage=a.stage,
                clear_snooze=a.is_snooze,
            )
            for a in quiet_release_due
        )
        outgoing.append(
            OutgoingAlert(
                kind=AlertKind.QUIET_RELEASE,
                text=format_consolidated_alert(
                    quiet_release_due,
                    kind=AlertKind.QUIET_RELEASE,
                ),
                records=records,
                correlation_id=f"quiet_release:{now_local.strftime('%Y%m%d%H%M')}",
            )
        )

    normal_due.sort(key=_urgency_sort_key)
    if len(normal_due) > 5:
        records = tuple(
            AlertRecordRef(
                block_id=a.item.block_id,
                stage=a.stage,
                clear_snooze=a.is_snooze,
            )
            for a in normal_due
        )
        outgoing.append(
            OutgoingAlert(
                kind=AlertKind.RECOVERY,
                text=format_consolidated_alert(normal_due, kind=AlertKind.RECOVERY),
                records=records,
                correlation_id=f"batch:{now_local.strftime('%Y%m%d%H%M')}",
            )
        )
    else:
        for alert in normal_due:
            outgoing.append(
                OutgoingAlert(
                    kind=AlertKind.SNOOZE if alert.is_snooze else AlertKind.INDIVIDUAL,
                    text=format_single_alert(alert),
                    records=(
                        AlertRecordRef(
                            block_id=alert.item.block_id,
                            stage=alert.stage,
                            clear_snooze=alert.is_snooze,
                        ),
                    ),
                    correlation_id=f"alert:{alert.item.block_id}:{alert.stage}",
                )
            )

    due_ritual, unify_briefing = _decide_due_ritual(
        now=now_local,
        profile=profile,
        sent_rituals_today=sent_rituals_today,
        is_downtime_recovery=is_downtime_recovery,
        last_tick=last_tick_local,
    )

    return CycleDecision(
        alerts=outgoing,
        newly_unconfirmed=newly_unconfirmed,
        due_ritual=due_ritual,
        unify_briefing_with_recovery=unify_briefing,
        missed_downtime_minutes=downtime_minutes,
        suppressed_in_quiet_hours=suppressed_count,
    )
