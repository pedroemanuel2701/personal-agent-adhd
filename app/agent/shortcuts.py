"""Atalhos curtos determinísticos (zero LLM) e paliativo de boleto (RF-LEM-02/03/04/10, RF-REC-05)."""

from __future__ import annotations

import calendar
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Literal

from app.agent.tools import AgentToolkit
from app.config import TZ_SP, now_sp
from app.models import AgendaItem, ItemStatus, ItemType
from app.proactive.rules import is_in_quiet_hours
from app.repositories.markdown_repo import MarkdownRepository
from app.repositories.state_repo import StateRepository

SHORTCUT_ALERT_MAX_AGE_HOURS = 2.0
CONFIRMATION_TTL_MINUTES = 15

_ACK_WORDS: frozenset[str] = frozenset(
    {"ok", "vi", "visto", "to indo", "tô indo", "ciente", "beleza", "blz"}
)
_COMPLETE_WORDS: frozenset[str] = frozenset(
    {
        "feito",
        "paguei",
        "pago",
        "concluido",
        "concluído",
        "pronto",
        "ja fiz",
        "já fiz",
        "ja paguei",
        "já paguei",
    }
)
_YES_WORDS: frozenset[str] = frozenset(
    {"sim", "s", "cria", "criar", "pode criar", "claro", "quero", "pode"}
)
_NO_WORDS: frozenset[str] = frozenset(
    {"nao", "não", "n", "deixa", "cancela", "cancelar", "agora nao", "agora não"}
)

_RE_PURE_MINUTES = re.compile(r"^(\d{1,3})$")
_RE_SNOOZE_MIN = re.compile(
    r"^(?:(?:adia|adiar|lembra|me lembra)\s+)?(?:daqui\s+(?:a\s+)?)?(\d{1,3})\s*(?:m|min|mins|minuto|minutos)$"
)
_RE_SNOOZE_PREFIX_NUM = re.compile(r"^(?:adia|adiar)\s+(\d{1,3})$")
_RE_SNOOZE_HOURS = re.compile(
    r"^(?:(?:adia|adiar|lembra|me lembra)\s+)?(?:daqui\s+(?:a\s+)?)?(\d{1,2})\s*(?:h|hora|horas)(?:\s*(\d{1,2})\s*(?:m|min)?)?$"
)
_RE_SNOOZE_AT_TIME = re.compile(
    r"^(?:(?:adia|adiar)\s+)?(?:para\s+|pra\s+|ate\s+|até\s+|as\s+|às\s+)(\d{1,2})(?::(\d{2})|h(\d{2})?)$"
)


@dataclass(frozen=True)
class ShortcutIntent:
    action: Literal["ack", "complete", "snooze"]
    minutes: int | None = None
    until_time: str | None = None


def compute_next_month_date(original: date) -> date:
    """Retorna o mesmo dia no mês seguinte, ajustando para o último dia em meses menores (RF-REC-05 / D-08)."""
    if original.month == 12:
        year, month = original.year + 1, 1
    else:
        year, month = original.year, original.month + 1
    last_day = calendar.monthrange(year, month)[1]
    return date(year, month, min(original.day, last_day))


def _normalize(text: str) -> str:
    cleaned = re.sub(r"\s+", " ", text.strip().lower())
    return cleaned.rstrip("!.? ")


def parse_shortcut_intent(text: str) -> ShortcutIntent | None:
    """Interpreta comandos curtos de resposta a alerta sem chamar a LLM (RF-LEM-02/03/04)."""
    norm = _normalize(text)
    if not norm:
        return None

    if norm in _ACK_WORDS:
        return ShortcutIntent(action="ack")

    if norm in _COMPLETE_WORDS:
        return ShortcutIntent(action="complete")

    if m := _RE_PURE_MINUTES.match(norm):
        mins = int(m.group(1))
        if 1 <= mins <= 720:
            return ShortcutIntent(action="snooze", minutes=mins)
        return None

    if m := _RE_SNOOZE_PREFIX_NUM.match(norm):
        mins = int(m.group(1))
        if 1 <= mins <= 720:
            return ShortcutIntent(action="snooze", minutes=mins)
        return None

    if m := _RE_SNOOZE_MIN.match(norm):
        mins = int(m.group(1))
        if 1 <= mins <= 720:
            return ShortcutIntent(action="snooze", minutes=mins)
        return None

    if m := _RE_SNOOZE_HOURS.match(norm):
        hours = int(m.group(1))
        extra_m = int(m.group(2)) if m.group(2) else 0
        total = hours * 60 + extra_m
        if 1 <= total <= 720:
            return ShortcutIntent(action="snooze", minutes=total)
        return None

    if m := _RE_SNOOZE_AT_TIME.match(norm):
        hour = int(m.group(1))
        minute = int(m.group(2) or m.group(3) or 0)
        if 0 <= hour <= 23 and 0 <= minute <= 59:
            return ShortcutIntent(action="snooze", until_time=f"{hour:02d}:{minute:02d}")
        return None

    return None


class ShortcutHandler:
    """Executa atalhos curtos determinísticos e confirmações pendentes antes da LLM."""

    def __init__(
        self,
        *,
        markdown_repo: MarkdownRepository,
        state_repo: StateRepository,
        toolkit: AgentToolkit,
        clock: Callable[[], datetime] = now_sp,
    ) -> None:
        self.markdown_repo = markdown_repo
        self.state_repo = state_repo
        self.toolkit = toolkit
        self._clock = clock

    def _now(self) -> datetime:
        current = self._clock()
        return current.astimezone(TZ_SP) if current.tzinfo else current.replace(tzinfo=TZ_SP)

    async def try_handle(self, text: str) -> str | None:
        """Tenta responder deterministicamente; retorna None para delegar à LLM."""
        now = self._now()
        norm = _normalize(text)

        disambig = self.state_repo.get_pending_confirmation("shortcut_disambiguation", now=now)
        if disambig is not None:
            reply = await self._handle_disambiguation_reply(norm, disambig, now)
            if reply is not None:
                return reply

        expired_confirm = self.state_repo.get_pending_confirmation("expired_alert_confirm", now=now)
        if expired_confirm is not None:
            reply = await self._handle_expired_confirm_reply(norm, expired_confirm, now)
            if reply is not None:
                return reply

        next_boleto = self.state_repo.get_pending_confirmation("next_month_boleto", now=now)
        if next_boleto is not None:
            reply = await self._handle_next_month_boleto_reply(norm, next_boleto, now)
            if reply is not None:
                return reply

        intent = parse_shortcut_intent(text)
        if intent is None:
            return None

        return await self._execute_shortcut_against_last_alert(intent, now)

    async def _handle_next_month_boleto_reply(
        self,
        norm: str,
        payload: dict[str, object],
        now: datetime,
    ) -> str | None:
        if norm in _YES_WORDS:
            self.state_repo.clear_pending_confirmation("next_month_boleto")
            orig_date = date.fromisoformat(str(payload["due_date"]))
            next_date = compute_next_month_date(orig_date)
            res = await self.toolkit.criar_item(
                title=str(payload["title"]),
                tipo="boleto",
                data=next_date.isoformat(),
                hora=str(payload["due_time"]) if payload.get("due_time") else None,
                valor=str(payload["amount"]) if payload.get("amount") else None,
                obs=str(payload["obs"]) if payload.get("obs") else None,
            )
            if res.get("status") == "ok":
                return str(res["confirmacao_eco"])
            return str(res.get("message", "Não consegui criar o boleto do próximo mês."))

        if norm in _NO_WORDS:
            self.state_repo.clear_pending_confirmation("next_month_boleto")
            return "Tudo certo, não criei o boleto do próximo mês."

        self.state_repo.clear_pending_confirmation("next_month_boleto")
        return None

    async def _handle_disambiguation_reply(
        self,
        norm: str,
        payload: dict[str, object],
        now: datetime,
    ) -> str | None:
        if norm in _NO_WORDS:
            self.state_repo.clear_pending_confirmation("shortcut_disambiguation")
            return "Tudo bem, cancelado. Se precisar, diga o nome do item."

        candidates = list(payload.get("candidates", []))  # type: ignore[arg-type]
        selected: dict[str, object] | None = None
        if norm.isdigit():
            idx = int(norm) - 1
            if 0 <= idx < len(candidates):
                selected = candidates[idx]
        else:
            matches = [c for c in candidates if norm and norm in str(c["title"]).lower()]
            if len(matches) == 1:
                selected = matches[0]

        if selected is None:
            self.state_repo.clear_pending_confirmation("shortcut_disambiguation")
            return None

        self.state_repo.clear_pending_confirmation("shortcut_disambiguation")
        intent = ShortcutIntent(
            action=payload["action"],  # type: ignore[arg-type]
            minutes=payload.get("minutes"),  # type: ignore[arg-type]
            until_time=payload.get("until_time"),  # type: ignore[arg-type]
        )
        return await self._apply_intent_to_block(
            block_id=str(selected["block_id"]),
            stage=str(selected.get("stage") or ""),
            intent=intent,
            now=now,
        )

    async def _handle_expired_confirm_reply(
        self,
        norm: str,
        payload: dict[str, object],
        now: datetime,
    ) -> str | None:
        if norm in _YES_WORDS:
            self.state_repo.clear_pending_confirmation("expired_alert_confirm")
            intent = ShortcutIntent(
                action=payload["action"],  # type: ignore[arg-type]
                minutes=payload.get("minutes"),  # type: ignore[arg-type]
                until_time=payload.get("until_time"),  # type: ignore[arg-type]
            )
            return await self._apply_intent_to_block(
                block_id=str(payload["block_id"]),
                stage=str(payload.get("stage") or ""),
                intent=intent,
                now=now,
            )

        if norm in _NO_WORDS:
            self.state_repo.clear_pending_confirmation("expired_alert_confirm")
            return "Beleza! Qual item você quer atualizar?"

        self.state_repo.clear_pending_confirmation("expired_alert_confirm")
        return None

    async def _execute_shortcut_against_last_alert(
        self,
        intent: ShortcutIntent,
        now: datetime,
    ) -> str | None:
        agenda_res = await self.markdown_repo.read_agenda(auto_assign_ids=False)
        pending_by_id: dict[str, AgendaItem] = {
            it.block_id: it for it in agenda_res.items if it.status == ItemStatus.PENDENTE
        }

        recent = [
            a
            for a in self.state_repo.get_unresolved_alerts(
                now=now, within_hours=SHORTCUT_ALERT_MAX_AGE_HOURS
            )
            if a["block_id"] in pending_by_id
        ]

        if len(recent) == 1:
            target = recent[0]
            return await self._apply_intent_to_block(
                block_id=str(target["block_id"]),
                stage=str(target["stage"]),
                intent=intent,
                now=now,
            )

        if len(recent) > 1:
            candidates = [
                {
                    "block_id": str(a["block_id"]),
                    "stage": str(a["stage"]),
                    "title": pending_by_id[str(a["block_id"])].title,
                }
                for a in recent[:5]
            ]
            self.state_repo.set_pending_confirmation(
                "shortcut_disambiguation",
                {
                    "action": intent.action,
                    "minutes": intent.minutes,
                    "until_time": intent.until_time,
                    "candidates": candidates,
                },
                expires_at=now + timedelta(minutes=CONFIRMATION_TTL_MINUTES),
                now=now,
            )
            lines = ["Tive mais de um alerta recente sem resposta. A qual você se refere?"]
            for i, cand in enumerate(candidates, start=1):
                lines.append(f"{i}. {cand['title']}")
            lines.append("Responda com o número (1, 2...).")
            return "\n".join(lines)

        older = [
            a
            for a in self.state_repo.get_unresolved_alerts(now=now, within_hours=None)
            if a["block_id"] in pending_by_id
        ]
        if older:
            latest = older[0]
            item = pending_by_id[str(latest["block_id"])]
            self.state_repo.set_pending_confirmation(
                "expired_alert_confirm",
                {
                    "action": intent.action,
                    "minutes": intent.minutes,
                    "until_time": intent.until_time,
                    "block_id": item.block_id,
                    "stage": str(latest["stage"]),
                    "title": item.title,
                },
                expires_at=now + timedelta(minutes=CONFIRMATION_TTL_MINUTES),
                now=now,
            )
            return (
                f"O último alerta foi de *{item.title}* há mais de 2h. "
                "Confirma que você se refere a ele? (responda *sim* ou *não*)"
            )

        return None

    async def _apply_intent_to_block(
        self,
        *,
        block_id: str,
        stage: str,
        intent: ShortcutIntent,
        now: datetime,
    ) -> str:
        agenda_res = await self.markdown_repo.read_agenda(auto_assign_ids=False)
        item = next((it for it in agenda_res.items if it.block_id == block_id), None)
        if item is None:
            return "Não encontrei esse item na sua agenda."

        if intent.action == "ack":
            self.state_repo.acknowledge_alert(block_id, now=now)
            return (
                f"Anotado que você viu *{item.title}*. "
                "Não vou cobrar de novo este alerta (o item segue pendente)."
            )

        if intent.action == "complete":
            res = await self.toolkit.concluir_item(block_id=block_id)
            if res.get("status") == "already_completed":
                return f"*{item.title}* já estava marcado como concluído."
            if res.get("status") != "ok":
                return str(res.get("message", "Não consegui concluir o item."))

            if item.item_type == ItemType.BOLETO and item.due_date is not None:
                return f"Feito! Boleto *{item.title}* marcado como pago. Criar o do próximo mês? (responda *sim* ou *não*)"
            return f"Feito! *{item.title}* marcado como concluído."

        res = await self.toolkit.adiar_lembrete(
            block_id=block_id,
            minutos=intent.minutes,
            ate_horario=intent.until_time,
        )
        if res.get("status") != "ok":
            return str(res.get("message", "Não consegui adiar o lembrete."))

        until_dt = datetime.fromisoformat(str(res["snooze_until"]))
        reply = (
            f"Adiado! Vou te lembrar de *{item.title}* às {until_dt.strftime('%H:%M')} "
            f"({until_dt.strftime('%d/%m')})."
        )
        profile_res = await self.markdown_repo.read_profile()
        if is_in_quiet_hours(until_dt, profile_res.profile) and not item.ignorar_silencio:
            reply += (
                f" Obs.: cai na sua janela de silêncio, então envio às "
                f"{profile_res.profile.silencio_fim.strftime('%H:%M')}."
            )
        snooze_count = int(res.get("snooze_count", 1))
        if snooze_count >= 3:
            reply += (
                f"\nEsse item já foi adiado {snooze_count} vezes — "
                "prefere remarcar para outro dia ou cancelar?"
            )
        return reply
