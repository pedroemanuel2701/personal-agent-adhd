"""Tools CRUD do Pharos sobre agenda.md, metas.md, perfil.md (read-only) e SQLite.

Garante:
- Relógio `now` injetável com timezone America/Sao_Paulo
- Eco explícito de interpretação de data/hora com dia da semana (RF-ITM-04)
- Bloqueio de datas no passado sem confirmação (RF-ITM-05)
- Desambiguação obrigatória quando busca casa com >1 item (RF-ITM-08, RN-05)
- Trilha de undo validada por block_id (RF-ITM-12, RF-INT-05)
- perfil.md estritamente somente leitura (RF-PER-02)
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import date, datetime, time, timedelta
from difflib import get_close_matches
from typing import Any

from app.config import TZ_SP, now_sp
from app.models import (
    AgendaItem,
    GoalItem,
    GoalStatus,
    ItemStatus,
    ItemType,
)
from app.repositories.markdown_repo import MarkdownRepository
from app.repositories.state_repo import StateRepository

_WEEKDAYS_PT = [
    "segunda",
    "terça",
    "quarta",
    "quinta",
    "sexta",
    "sábado",
    "domingo",
]


def format_date_echo(
    *,
    item_type: ItemType,
    title: str,
    due_date: date | None,
    due_time: time | None,
    dia_inteiro: bool = False,
    amount: str | None = None,
    prefix: str = "Anotado",
) -> str:
    """Formata a confirmação explícita exigida pelo RF-ITM-04."""
    parts = [f"{prefix}: {item_type.value} '{title}'"]
    if due_date is not None:
        weekday = _WEEKDAYS_PT[due_date.weekday()]
        date_str = due_date.strftime("%d/%m/%Y")
        if due_time is not None:
            parts.append(f"{weekday}, {date_str} às {due_time.strftime('%H:%M')}")
        elif dia_inteiro:
            parts.append(f"{weekday}, {date_str} (dia inteiro)")
        else:
            parts.append(f"{weekday}, {date_str}")
    if amount:
        parts.append(amount)
    return ", ".join(parts) + "."


def _is_in_quiet_hours(target_time: time, start: time, end: time) -> bool:
    """Verifica se `target_time` cai dentro da janela de silêncio [start, end)."""
    if start == end:
        return False
    if start < end:
        return start <= target_time < end
    # Janela cruza a meia-noite (ex.: 23:00 → 07:30)
    return target_time >= start or target_time < end


def _serialize_item(item: AgendaItem, now: datetime) -> dict[str, Any]:
    return {
        "block_id": item.block_id,
        "status": item.status.value,
        "title": item.title,
        "tipo": item.item_type.value,
        "data": item.due_date.isoformat() if item.due_date else None,
        "dia_semana": _WEEKDAYS_PT[item.due_date.weekday()] if item.due_date else None,
        "hora": item.due_time.strftime("%H:%M") if item.due_time else None,
        "valor": item.amount,
        "critica": item.is_critical,
        "dia_inteiro": item.dia_inteiro,
        "ignorar_silencio": item.ignorar_silencio,
        "local": item.local,
        "obs": item.obs,
        "atrasado": item.is_overdue(now),
    }


def _serialize_goal(goal: GoalItem, now: datetime) -> dict[str, Any]:
    return {
        "block_id": goal.block_id,
        "title": goal.title,
        "status": goal.status.value,
        "periodo": goal.periodo,
        "prazo": goal.prazo.isoformat() if goal.prazo else None,
        "progresso": goal.progresso,
        "principal": goal.principal,
        "atrasada": goal.is_overdue(now),
    }


class AgentToolkit:
    """Conjunto de tools executáveis pelo agente (e testáveis diretamente sem LLM)."""

    def __init__(
        self,
        markdown_repo: MarkdownRepository,
        state_repo: StateRepository,
        clock: Callable[[], datetime] = now_sp,
    ) -> None:
        self.markdown_repo = markdown_repo
        self.state_repo = state_repo
        self._clock = clock

    def now(self) -> datetime:
        current = self._clock()
        return current.astimezone(TZ_SP) if current.tzinfo else current.replace(tzinfo=TZ_SP)

    def _resolve_item(
        self,
        items: list[AgendaItem],
        *,
        block_id: str | None = None,
        busca: str | None = None,
        only_pending: bool = False,
        prefer_pending: bool = False,
    ) -> tuple[AgendaItem | None, dict[str, Any] | None]:
        """Localiza um único item com desambiguação obrigatória (RF-ITM-08, RN-05)."""
        now = self.now()

        if block_id:
            clean_id = block_id.lstrip("^").strip().lower()
            found = next((it for it in items if it.block_id == clean_id), None)
            if found is None:
                return None, {
                    "status": "not_found",
                    "message": f"Nenhum item encontrado com ID '^{clean_id}'.",
                }
            if only_pending and found.status != ItemStatus.PENDENTE:
                return None, {
                    "status": "invalid_state",
                    "message": (
                        f"O item '{found.title}' já está '{found.status.value}' "
                        "e não pode receber esta ação."
                    ),
                    "item": _serialize_item(found, now),
                }
            return found, None

        if not busca or not busca.strip():
            return None, {
                "status": "error",
                "message": "Informe 'block_id' ou 'busca' para identificar o item.",
            }

        query = busca.strip().lower()

        def _find_matches(candidate_pool: list[AgendaItem]) -> list[AgendaItem]:
            exact = [it for it in candidate_pool if it.title.lower() == query]
            return exact if exact else [it for it in candidate_pool if query in it.title.lower()]

        pending_pool = [it for it in items if it.status == ItemStatus.PENDENTE]

        if only_pending:
            pool = pending_pool
            matches = _find_matches(pool)
        elif prefer_pending:
            matches = _find_matches(pending_pool)
            pool = pending_pool
            if not matches:
                # Nenhum pendente casou: busca no histórico (ex.: detectar já concluído no RF-ITM-08)
                pool = items
                matches = _find_matches(items)
        else:
            pool = items
            matches = _find_matches(items)

        if len(matches) == 1:
            return matches[0], None

        if len(matches) > 1:
            return None, {
                "status": "ambiguous",
                "message": (
                    f"Encontrei {len(matches)} itens parecidos com '{busca}'. "
                    "Pergunte ao usuário qual deles ele quer alterar."
                ),
                "candidates": [_serialize_item(it, now) for it in matches],
            }

        # Nenhum match direto — sugerir títulos parecidos (RF-ITM-08)
        titles = [it.title for it in pool]
        suggestions = get_close_matches(busca.strip(), titles, n=3, cutoff=0.4)
        return None, {
            "status": "not_found",
            "message": f"Não encontrei nenhum item correspondente a '{busca}'.",
            "suggestions": suggestions,
        }

    # -------------------------------------------------------------------------
    # Tools de Agenda
    # -------------------------------------------------------------------------

    async def criar_item(
        self,
        *,
        title: str,
        tipo: str,
        data: str | None = None,
        hora: str | None = None,
        valor: str | None = None,
        critica: bool = False,
        dia_inteiro: bool = False,
        ignorar_silencio: bool = False,
        local: str | None = None,
        obs: str | None = None,
        confirmar_passado: bool = False,
    ) -> dict[str, Any]:
        """Cria um novo item em agenda.md com validação, eco de data e registro de undo."""
        now = self.now()
        try:
            item_type = ItemType(tipo.strip().lower())
        except ValueError:
            return {
                "status": "error",
                "message": f"Tipo inválido '{tipo}'. Use: compromisso, boleto ou tarefa.",
            }

        parsed_date: date | None = None
        if data:
            try:
                parsed_date = date.fromisoformat(data.strip())
            except ValueError:
                return {"status": "error", "message": f"Data inválida '{data}'. Use YYYY-MM-DD."}

        parsed_time: time | None = None
        if hora:
            try:
                parts = hora.strip().split(":")
                if len(parts) != 2:
                    raise ValueError
                parsed_time = time(int(parts[0]), int(parts[1]))
            except ValueError:
                return {"status": "error", "message": f"Horário inválido '{hora}'. Use HH:MM."}

        # RF-ITM-05: checar data/hora no passado
        if parsed_date is not None and not confirmar_passado:
            is_past = False
            if parsed_time is not None:
                is_past = datetime.combine(parsed_date, parsed_time, tzinfo=TZ_SP) < now
            else:
                is_past = parsed_date < now.date()
            if is_past:
                return {
                    "status": "needs_confirmation",
                    "reason": "past_datetime",
                    "message": (
                        f"A data informada ({data}{f' {hora}' if hora else ''}) já passou. "
                        "Pergunte ao usuário se ele quis dizer outra data antes de gravar."
                    ),
                }

        try:
            item, new_line, conflicts = await self.markdown_repo.create_agenda_item(
                title=title,
                item_type=item_type,
                due_date=parsed_date,
                due_time=parsed_time,
                amount=valor,
                critica=critica,
                dia_inteiro=dia_inteiro,
                ignorar_silencio=ignorar_silencio,
                local=local,
                obs=obs,
            )
        except ValueError as exc:
            return {"status": "error", "message": str(exc)}

        self.state_repo.record_undo(
            file_name="agenda.md",
            block_id=item.block_id,
            operation="create",
            previous_line=None,
            new_line=new_line,
            now=now,
        )

        notes: list[str] = []

        # RF-ITM-05: criação tardia (avisa tempo restante)
        due_dt = item.due_datetime(TZ_SP)
        if due_dt is not None:
            delta_min = int((due_dt - now).total_seconds() // 60)
            if 0 <= delta_min <= 60:
                notes.append(f"Atenção: falta apenas {delta_min} min para o horário.")

        # RF-LEM-06: avisar se horário cai dentro da janela de silêncio
        if parsed_time is not None and not ignorar_silencio:
            prof_res = await self.markdown_repo.read_profile()
            prof = prof_res.profile
            if _is_in_quiet_hours(parsed_time, prof.silencio_inicio, prof.silencio_fim):
                notes.append(
                    f"Esse horário cai na sua janela de silêncio "
                    f"({prof.silencio_inicio.strftime('%H:%M')}–{prof.silencio_fim.strftime('%H:%M')}). "
                    "Pergunte se deseja marcar exceção de silêncio."
                )

        echo = format_date_echo(
            item_type=item.item_type,
            title=item.title,
            due_date=item.due_date,
            due_time=item.due_time,
            dia_inteiro=item.dia_inteiro,
            amount=item.amount,
        )

        return {
            "status": "ok",
            "confirmacao_eco": echo,
            "item": _serialize_item(item, now),
            "notes": notes,
            "sync_conflicts": conflicts,
        }

    async def listar_itens(
        self,
        *,
        periodo: str | None = None,
        data_inicio: str | None = None,
        data_fim: str | None = None,
        tipo: str | None = None,
        situacao: str = "pendentes",
        busca: str | None = None,
        limite: int = 5,
        mostrar_todos: bool = False,
    ) -> dict[str, Any]:
        """Consulta itens da agenda em ordem cronológica, separando com hora e sem hora (RF-ITM-07)."""
        now = self.now()
        today = now.date()
        res = await self.markdown_repo.read_agenda(auto_assign_ids=True)

        start_date: date | None = None
        end_date: date | None = None

        if periodo:
            p = periodo.strip().lower()
            if p == "hoje":
                start_date = end_date = today
            elif p in {"amanha", "amanhã"}:
                start_date = end_date = today + timedelta(days=1)
            elif p == "semana":
                start_date = today
                end_date = today + timedelta(days=6)

        if data_inicio:
            try:
                start_date = date.fromisoformat(data_inicio.strip())
            except ValueError:
                return {"status": "error", "message": f"data_inicio inválida: '{data_inicio}'."}
        if data_fim:
            try:
                end_date = date.fromisoformat(data_fim.strip())
            except ValueError:
                return {"status": "error", "message": f"data_fim inválida: '{data_fim}'."}

        sit = situacao.strip().lower()
        type_filter: ItemType | None = None
        if tipo:
            try:
                type_filter = ItemType(tipo.strip().lower())
            except ValueError:
                return {"status": "error", "message": f"Tipo inválido: '{tipo}'."}

        filtered: list[AgendaItem] = []
        for it in res.items:
            if sit == "pendentes" and it.status != ItemStatus.PENDENTE:
                continue
            elif sit == "atrasados" and not it.is_overdue(now):
                continue
            elif sit in {"concluidos", "concluídos"} and it.status != ItemStatus.CONCLUIDO:
                continue
            elif sit == "cancelados" and it.status != ItemStatus.CANCELADO:
                continue

            if type_filter is not None and it.item_type != type_filter:
                continue

            if busca and busca.strip().lower() not in it.title.lower():
                continue

            if start_date is not None or end_date is not None:
                if it.due_date is None:
                    continue
                if start_date is not None and it.due_date < start_date:
                    continue
                if end_date is not None and it.due_date > end_date:
                    continue

            filtered.append(it)

        # RF-ITM-07: ordem cronológica; itens com hora separados de dia inteiro / sem hora
        com_hora = [it for it in filtered if it.due_date is not None and it.due_time is not None]
        sem_hora = [it for it in filtered if it.due_date is None or it.due_time is None]

        com_hora.sort(key=lambda it: (it.due_date, it.due_time))  # type: ignore[arg-type,return-value]
        sem_hora.sort(key=lambda it: (it.due_date or date.max, it.title.lower()))

        # RF-ITM-07 + RF-RIT-03: teto por seção (padrão N=5), salvo mostrar_todos=True
        if not mostrar_todos and limite > 0:
            com_hora_visiveis = com_hora[:limite]
            com_hora_restantes = max(0, len(com_hora) - limite)
            sem_hora_visiveis = sem_hora[:limite]
            sem_hora_restantes = max(0, len(sem_hora) - limite)
        else:
            com_hora_visiveis = com_hora
            com_hora_restantes = 0
            sem_hora_visiveis = sem_hora
            sem_hora_restantes = 0

        return {
            "status": "ok",
            "agora": now.isoformat(),
            "com_hora": [_serialize_item(it, now) for it in com_hora_visiveis],
            "com_hora_restantes": com_hora_restantes,
            "dia_inteiro_ou_sem_hora": [_serialize_item(it, now) for it in sem_hora_visiveis],
            "sem_hora_restantes": sem_hora_restantes,
            "total": len(filtered),
            "parse_errors": [e.model_dump() for e in res.errors],
            "parse_warnings": [w.model_dump() for w in res.warnings],
            "sync_conflicts": res.sync_conflicts,
        }

    async def editar_item(
        self,
        *,
        block_id: str | None = None,
        busca: str | None = None,
        novo_titulo: str | None = None,
        novo_tipo: str | None = None,
        nova_data: str | None = None,
        nova_hora: str | None = None,
        novo_valor: str | None = None,
        critica: bool | None = None,
        dia_inteiro: bool | None = None,
        ignorar_silencio: bool | None = None,
        local: str | None = None,
        obs: str | None = None,
        confirmar_passado: bool = False,
    ) -> dict[str, Any]:
        """Edita ou remarca um item preservando seu ^block_id (RF-ITM-09, RF-ITM-10)."""
        now = self.now()
        res = await self.markdown_repo.read_agenda(auto_assign_ids=True)
        target, err = self._resolve_item(
            res.items, block_id=block_id, busca=busca, prefer_pending=True
        )
        if err is not None:
            return err
        assert target is not None

        parsed_type: ItemType | None = None
        if novo_tipo is not None:
            try:
                parsed_type = ItemType(novo_tipo.strip().lower())
            except ValueError:
                return {"status": "error", "message": f"Tipo inválido '{novo_tipo}'."}

        parsed_date: date | None = None
        if nova_data is not None:
            try:
                parsed_date = date.fromisoformat(nova_data.strip())
            except ValueError:
                return {"status": "error", "message": f"Data inválida '{nova_data}'."}

        parsed_time: time | None = None
        if nova_hora is not None:
            try:
                parts = nova_hora.strip().split(":")
                if len(parts) != 2:
                    raise ValueError
                parsed_time = time(int(parts[0]), int(parts[1]))
            except ValueError:
                return {"status": "error", "message": f"Horário inválido '{nova_hora}'."}

        effective_date = parsed_date if parsed_date is not None else target.due_date
        effective_time = parsed_time if parsed_time is not None else target.due_time
        if (parsed_date is not None or parsed_time is not None) and effective_date and not confirmar_passado:
            is_past = (
                datetime.combine(effective_date, effective_time, tzinfo=TZ_SP) < now
                if effective_time is not None
                else effective_date < now.date()
            )
            if is_past:
                return {
                    "status": "needs_confirmation",
                    "reason": "past_datetime",
                    "message": "A nova data/hora já passou. Pergunte ao usuário antes de remarcar.",
                }

        try:
            updated, prev_line, new_line, conflicts = await self.markdown_repo.update_agenda_item(
                target.block_id,
                title=novo_titulo,
                item_type=parsed_type,
                due_date=parsed_date,
                due_time=parsed_time,
                amount=novo_valor,
                critica=critica,
                dia_inteiro=dia_inteiro,
                ignorar_silencio=ignorar_silencio,
                local=local,
                obs=obs,
            )
        except ValueError as exc:
            return {"status": "error", "message": str(exc)}

        self.state_repo.record_undo(
            file_name="agenda.md",
            block_id=updated.block_id,
            operation="update",
            previous_line=prev_line,
            new_line=new_line,
            now=now,
        )

        # RF-ITM-10: se data ou hora mudou, reseta alertas antigos do cronograma
        if updated.due_date != target.due_date or updated.due_time != target.due_time:
            self.state_repo.reset_schedule_alerts(updated.block_id)

        echo = format_date_echo(
            item_type=updated.item_type,
            title=updated.title,
            due_date=updated.due_date,
            due_time=updated.due_time,
            dia_inteiro=updated.dia_inteiro,
            amount=updated.amount,
            prefix="Atualizado",
        )

        return {
            "status": "ok",
            "confirmacao_eco": echo,
            "item": _serialize_item(updated, now),
            "sync_conflicts": conflicts,
        }

    async def concluir_item(
        self,
        *,
        block_id: str | None = None,
        busca: str | None = None,
    ) -> dict[str, Any]:
        """Marca um item como concluído (ou pago, no caso de boleto) (RF-ITM-08)."""
        now = self.now()
        res = await self.markdown_repo.read_agenda(auto_assign_ids=True)
        target, err = self._resolve_item(
            res.items, block_id=block_id, busca=busca, prefer_pending=True
        )
        if err is not None:
            return err
        assert target is not None

        if target.status == ItemStatus.CONCLUIDO:
            return {
                "status": "already_completed",
                "message": f"O item '{target.title}' já estava marcado como concluído.",
                "item": _serialize_item(target, now),
            }

        updated, prev_line, new_line, conflicts = await self.markdown_repo.update_agenda_item(
            target.block_id,
            status=ItemStatus.CONCLUIDO,
        )
        self.state_repo.record_undo(
            file_name="agenda.md",
            block_id=updated.block_id,
            operation="status_change",
            previous_line=prev_line,
            new_line=new_line,
            now=now,
        )
        self.state_repo.clear_alerts_for_item(updated.block_id, now=now)

        # RF-REC-05: paliativo de recorrência para boletos — perguntar se cria o do próximo mês
        extra_fields: dict[str, Any] = {}
        if updated.item_type == ItemType.BOLETO and updated.due_date is not None:
            self.state_repo.set_pending_confirmation(
                "next_month_boleto",
                {
                    "block_id": updated.block_id,
                    "title": updated.title,
                    "due_date": updated.due_date.isoformat(),
                    "due_time": updated.due_time.strftime("%H:%M") if updated.due_time else None,
                    "amount": updated.amount,
                    "obs": updated.obs,
                },
                expires_at=now + timedelta(hours=2),
                now=now,
            )
            extra_fields["perguntar_proximo_mes"] = "Criar o do próximo mês?"

        return {
            "status": "ok",
            "message": f"Item '{updated.title}' marcado como concluído.",
            "item": _serialize_item(updated, now),
            "sync_conflicts": conflicts,
            **extra_fields,
        }

    async def cancelar_item(
        self,
        *,
        block_id: str | None = None,
        busca: str | None = None,
    ) -> dict[str, Any]:
        """Marca um item como cancelado (preservando histórico) (RF-ITM-11)."""
        now = self.now()
        res = await self.markdown_repo.read_agenda(auto_assign_ids=True)
        target, err = self._resolve_item(
            res.items, block_id=block_id, busca=busca, only_pending=True
        )
        if err is not None:
            return err
        assert target is not None

        updated, prev_line, new_line, conflicts = await self.markdown_repo.update_agenda_item(
            target.block_id,
            status=ItemStatus.CANCELADO,
        )
        self.state_repo.record_undo(
            file_name="agenda.md",
            block_id=updated.block_id,
            operation="status_change",
            previous_line=prev_line,
            new_line=new_line,
            now=now,
        )
        self.state_repo.clear_alerts_for_item(updated.block_id, now=now)

        return {
            "status": "ok",
            "message": f"Item '{updated.title}' marcado como cancelado.",
            "item": _serialize_item(updated, now),
            "sync_conflicts": conflicts,
        }

    async def adiar_lembrete(
        self,
        *,
        block_id: str | None = None,
        busca: str | None = None,
        minutos: int | None = None,
        ate_horario: str | None = None,
    ) -> dict[str, Any]:
        """Adia o lembrete de um item sem alterar sua data/hora em agenda.md (RF-ITM-09)."""
        now = self.now()
        res = await self.markdown_repo.read_agenda(auto_assign_ids=True)
        target, err = self._resolve_item(
            res.items, block_id=block_id, busca=busca, only_pending=True
        )
        if err is not None:
            return err
        assert target is not None

        until_dt: datetime | None = None
        if minutos is not None:
            if minutos <= 0:
                return {"status": "error", "message": "Informe uma quantidade positiva de minutos."}
            until_dt = now + timedelta(minutes=minutos)
        elif ate_horario:
            raw = ate_horario.strip()
            try:
                if len(raw) == 5 and ":" in raw:
                    h, m = map(int, raw.split(":"))
                    until_dt = datetime.combine(now.date(), time(h, m), tzinfo=TZ_SP)
                    if until_dt <= now:
                        until_dt += timedelta(days=1)
                else:
                    dt = datetime.fromisoformat(raw)
                    until_dt = dt.astimezone(TZ_SP) if dt.tzinfo else dt.replace(tzinfo=TZ_SP)
            except ValueError:
                return {
                    "status": "error",
                    "message": f"Horário de adiamento inválido: '{ate_horario}'. Use HH:MM ou YYYY-MM-DD HH:MM.",
                }
        else:
            return {
                "status": "error",
                "message": "Informe 'minutos' ou 'ate_horario' para adiar o lembrete.",
            }

        # RF-ITM-09: se o adiamento cair depois do horário/vencimento, avisa e sugere remarcar
        due_dt = target.due_datetime(TZ_SP)
        if due_dt is not None and until_dt > due_dt:
            return {
                "status": "needs_reschedule",
                "message": (
                    f"O adiamento ({until_dt.strftime('%d/%m %H:%M')}) cai depois do horário "
                    f"de '{target.title}' ({due_dt.strftime('%d/%m %H:%M')}). "
                    "Pergunte ao usuário se prefere remarcar o item."
                ),
            }
        if due_dt is None and target.due_date is not None and until_dt.date() > target.due_date:
            return {
                "status": "needs_reschedule",
                "message": (
                    f"O adiamento ({until_dt.strftime('%d/%m/%Y')}) cai depois da data "
                    f"de '{target.title}' ({target.due_date.strftime('%d/%m/%Y')}). "
                    "Pergunte ao usuário se prefere remarcar o item."
                ),
            }

        count = self.state_repo.set_snooze(target.block_id, until_dt, now=now)
        notes: list[str] = []
        if count >= 3:
            notes.append(
                f"Este item já foi adiado {count} vezes. "
                "Pergunte de forma neutra se o usuário prefere remarcar ou cancelar."
            )

        return {
            "status": "ok",
            "message": (
                f"Lembrete de '{target.title}' adiado para "
                f"{until_dt.strftime('%d/%m/%Y às %H:%M')} (a data do item não foi alterada)."
            ),
            "block_id": target.block_id,
            "snooze_until": until_dt.isoformat(),
            "snooze_count": count,
            "notes": notes,
        }

    async def desfazer_ultima_acao(self) -> dict[str, Any]:
        """Desfaz a última alteração do agente se o arquivo não tiver sido editado à mão (RF-ITM-12)."""
        now = self.now()
        record = self.state_repo.get_latest_undo()
        if record is None:
            return {
                "status": "empty",
                "message": "Não há nenhuma ação recente do agente para desfazer.",
            }

        result = await self.markdown_repo.apply_undo(record)
        if result.success and record.id is not None:
            self.state_repo.mark_undo_applied(record.id, now=now)
            return {
                "status": "ok",
                "message": result.message,
                "block_id": result.block_id,
            }

        return {
            "status": "conflict",
            "message": result.message,
            "block_id": result.block_id,
            "current_line": result.current_line,
            "expected_line": result.expected_line,
        }

    # -------------------------------------------------------------------------
    # Tools de Metas
    # -------------------------------------------------------------------------

    async def listar_metas(self, *, status: str | None = None) -> dict[str, Any]:
        """Lista metas registradas em metas.md."""
        now = self.now()
        res = await self.markdown_repo.read_goals(auto_assign_ids=True)
        goals = res.goals
        if status:
            s_norm = status.strip().lower().replace("í", "i")
            goals = [g for g in goals if g.status.value == s_norm]
        return {
            "status": "ok",
            "metas": [_serialize_goal(g, now) for g in goals],
            "parse_errors": [e.model_dump() for e in res.errors],
            "sync_conflicts": res.sync_conflicts,
        }

    async def atualizar_meta(
        self,
        *,
        block_id: str | None = None,
        busca: str | None = None,
        title: str | None = None,
        status: str | None = None,
        periodo: str | None = None,
        prazo: str | None = None,
        progresso: str | None = None,
        principal: bool | None = None,
    ) -> dict[str, Any]:
        """Cria uma nova meta ou atualiza uma meta existente em metas.md."""
        now = self.now()
        target_id: str | None = None

        if block_id or busca:
            res = await self.markdown_repo.read_goals(auto_assign_ids=True)
            if block_id:
                clean_id = block_id.lstrip("^").strip().lower()
                found = next((g for g in res.goals if g.block_id == clean_id), None)
                if found is None:
                    return {"status": "not_found", "message": f"Meta '^{clean_id}' não encontrada."}
                target_id = found.block_id
            elif busca:
                q = busca.strip().lower()
                matches = [g for g in res.goals if q in g.title.lower()]
                if len(matches) == 1:
                    target_id = matches[0].block_id
                elif len(matches) > 1:
                    return {
                        "status": "ambiguous",
                        "message": "Mais de uma meta encontrada; pergunte qual atualizar.",
                        "candidates": [_serialize_goal(g, now) for g in matches],
                    }
                else:
                    return {"status": "not_found", "message": f"Meta '{busca}' não encontrada."}

        parsed_status: GoalStatus | None = None
        if status is not None:
            s_norm = status.strip().lower().replace("í", "i")
            try:
                parsed_status = GoalStatus(s_norm)
            except ValueError:
                return {
                    "status": "error",
                    "message": f"Status inválido '{status}'. Use: ativa, concluida ou abandonada.",
                }

        parsed_prazo: date | None = None
        if prazo is not None:
            try:
                parsed_prazo = date.fromisoformat(prazo.strip())
            except ValueError:
                return {"status": "error", "message": f"Prazo inválido '{prazo}'. Use YYYY-MM-DD."}

        try:
            goal, prev_line, new_line, conflicts = await self.markdown_repo.upsert_goal(
                block_id=target_id,
                title=title,
                status=parsed_status,
                periodo=periodo,
                prazo=parsed_prazo,
                progresso=progresso,
                principal=principal,
            )
        except ValueError as exc:
            return {"status": "error", "message": str(exc)}

        self.state_repo.record_undo(
            file_name="metas.md",
            block_id=goal.block_id,
            operation="create" if prev_line is None else "update",
            previous_line=prev_line,
            new_line=new_line,
            now=now,
        )

        return {
            "status": "ok",
            "meta": _serialize_goal(goal, now),
            "sync_conflicts": conflicts,
        }

    # -------------------------------------------------------------------------
    # Tool de Perfil (SOMENTE LEITURA — RF-PER-02)
    # -------------------------------------------------------------------------

    async def ler_perfil(self) -> dict[str, Any]:
        """Lê as preferências do usuário em perfil.md (somente leitura no MVP)."""
        res = await self.markdown_repo.read_profile()
        p = res.profile
        return {
            "status": "ok",
            "perfil": {
                "timezone": p.timezone,
                "acordar": p.acordar.strftime("%H:%M"),
                "dormir": p.dormir.strftime("%H:%M"),
                "silencio_inicio": p.silencio_inicio.strftime("%H:%M"),
                "silencio_fim": p.silencio_fim.strftime("%H:%M"),
                "briefing_matinal": p.briefing_matinal.strftime("%H:%M"),
                "checkin_noturno": p.checkin_noturno.strftime("%H:%M"),
                "aviso_sem_hora": p.aviso_sem_hora.strftime("%H:%M"),
                "tom": p.tom,
            },
            "parse_errors": [e.model_dump() for e in res.errors],
            "parse_warnings": [w.model_dump() for w in res.warnings],
            "sync_conflicts": res.sync_conflicts,
        }

    # -------------------------------------------------------------------------
    # Declarações JSON Schema para Gemini Interactions API + Dispatcher
    # -------------------------------------------------------------------------

    def get_tool_declarations(self) -> list[dict[str, Any]]:
        """Retorna as declarações de ferramentas no formato Interactions API (`type='function'`)."""
        return [
            {
                "type": "function",
                "name": "criar_item",
                "description": (
                    "Cria um novo item na agenda (compromisso, boleto ou tarefa). "
                    "Nunca use se faltar dado obrigatório ou se o horário for vago."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "title": {"type": "string", "description": "Título curto do item."},
                        "tipo": {
                            "type": "string",
                            "enum": ["compromisso", "boleto", "tarefa"],
                            "description": "Tipo do item.",
                        },
                        "data": {
                            "type": "string",
                            "description": "Data no formato YYYY-MM-DD (obrigatória para compromisso e boleto).",
                        },
                        "hora": {
                            "type": "string",
                            "description": "Horário 24h no formato HH:MM (obrigatório para compromisso, salvo dia_inteiro=true).",
                        },
                        "valor": {
                            "type": "string",
                            "description": "Valor monetário opcional para boleto, ex.: 'R$ 119,90'.",
                        },
                        "critica": {
                            "type": "boolean",
                            "description": "Marca uma tarefa como crítica.",
                        },
                        "dia_inteiro": {
                            "type": "boolean",
                            "description": "Indica compromisso de dia inteiro sem hora.",
                        },
                        "ignorar_silencio": {
                            "type": "boolean",
                            "description": "Exceção explícita à janela de silêncio.",
                        },
                        "local": {"type": "string", "description": "Local opcional."},
                        "obs": {"type": "string", "description": "Observação opcional."},
                        "confirmar_passado": {
                            "type": "boolean",
                            "description": "Use true somente após o usuário confirmar uma data no passado.",
                        },
                    },
                    "required": ["title", "tipo"],
                },
            },
            {
                "type": "function",
                "name": "listar_itens",
                "description": "Lista itens da agenda por período, tipo, situação ou busca.",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "periodo": {
                            "type": "string",
                            "enum": ["hoje", "amanha", "semana", "todos"],
                        },
                        "data_inicio": {"type": "string", "description": "YYYY-MM-DD"},
                        "data_fim": {"type": "string", "description": "YYYY-MM-DD"},
                        "tipo": {
                            "type": "string",
                            "enum": ["compromisso", "boleto", "tarefa"],
                        },
                        "situacao": {
                            "type": "string",
                            "enum": ["pendentes", "atrasados", "concluidos", "cancelados", "todos"],
                        },
                        "busca": {"type": "string", "description": "Trecho do título."},
                        "limite": {
                            "type": "integer",
                            "description": "Máximo de itens por seção (padrão 5, conforme RF-RIT-03).",
                        },
                        "mostrar_todos": {
                            "type": "boolean",
                            "description": "Use true quando o usuário pedir para ver todos os itens sem corte.",
                        },
                    },
                },
            },
            {
                "type": "function",
                "name": "editar_item",
                "description": "Edita ou remarca um item existente preservando seu block_id.",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "block_id": {"type": "string", "description": "Block ID de 6 caracteres."},
                        "busca": {"type": "string", "description": "Título ou trecho para localizar o item."},
                        "novo_titulo": {"type": "string"},
                        "novo_tipo": {
                            "type": "string",
                            "enum": ["compromisso", "boleto", "tarefa"],
                        },
                        "nova_data": {"type": "string", "description": "YYYY-MM-DD"},
                        "nova_hora": {"type": "string", "description": "HH:MM"},
                        "novo_valor": {"type": "string"},
                        "critica": {"type": "boolean"},
                        "dia_inteiro": {"type": "boolean"},
                        "ignorar_silencio": {"type": "boolean"},
                        "local": {"type": "string"},
                        "obs": {"type": "string"},
                        "confirmar_passado": {"type": "boolean"},
                    },
                },
            },
            {
                "type": "function",
                "name": "concluir_item",
                "description": "Marca um item como concluído (ou boleto como pago).",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "block_id": {"type": "string"},
                        "busca": {"type": "string"},
                    },
                },
            },
            {
                "type": "function",
                "name": "cancelar_item",
                "description": "Marca um item como cancelado sem apagar o histórico.",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "block_id": {"type": "string"},
                        "busca": {"type": "string"},
                    },
                },
            },
            {
                "type": "function",
                "name": "adiar_lembrete",
                "description": "Adia o lembrete de um item sem alterar a data/hora do item na agenda.",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "block_id": {"type": "string"},
                        "busca": {"type": "string"},
                        "minutos": {"type": "integer", "description": "Quantidade de minutos para adiar."},
                        "ate_horario": {
                            "type": "string",
                            "description": "Horário alvo (HH:MM ou YYYY-MM-DD HH:MM).",
                        },
                    },
                },
            },
            {
                "type": "function",
                "name": "desfazer_ultima_acao",
                "description": "Desfaz a última escrita feita pelo agente (se não houver edição manual posterior).",
                "parameters": {"type": "object", "properties": {}},
            },
            {
                "type": "function",
                "name": "listar_metas",
                "description": "Lista metas cadastradas em metas.md.",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "status": {
                            "type": "string",
                            "enum": ["ativa", "concluida", "abandonada"],
                        }
                    },
                },
            },
            {
                "type": "function",
                "name": "atualizar_meta",
                "description": "Cria uma nova meta ou atualiza progresso/status de uma meta existente.",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "block_id": {"type": "string"},
                        "busca": {"type": "string"},
                        "title": {"type": "string"},
                        "status": {
                            "type": "string",
                            "enum": ["ativa", "concluida", "abandonada"],
                        },
                        "periodo": {"type": "string"},
                        "prazo": {"type": "string", "description": "YYYY-MM-DD"},
                        "progresso": {"type": "string"},
                        "principal": {"type": "boolean"},
                    },
                },
            },
            {
                "type": "function",
                "name": "ler_perfil",
                "description": "Lê as preferências do usuário em perfil.md (somente leitura).",
                "parameters": {"type": "object", "properties": {}},
            },
        ]

    def _validate_tool_arguments(
        self,
        name: str,
        arguments: dict[str, Any],
    ) -> str | None:
        """Valida argumentos contra o JSON Schema declarado antes da execução (RNF-IA-02)."""
        if not isinstance(arguments, dict):
            return f"Argumentos inválidos para '{name}': esperado objeto JSON."

        decl = next((d for d in self.get_tool_declarations() if d["name"] == name), None)
        if decl is None:
            return f"Tool desconhecida: '{name}'."

        params = decl.get("parameters", {})
        properties: dict[str, dict[str, Any]] = params.get("properties", {})
        required: list[str] = params.get("required", [])

        for req_key in required:
            if req_key not in arguments or arguments[req_key] is None:
                return f"Parâmetro obrigatório ausente para '{name}': '{req_key}'."

        for key, value in arguments.items():
            if key not in properties:
                return f"Parâmetro desconhecido para '{name}': '{key}'."
            if value is None:
                continue
            prop_schema = properties[key]
            expected_type = prop_schema.get("type")
            if expected_type == "string" and not isinstance(value, str):
                return f"Parâmetro '{key}' de '{name}' deve ser string."
            if expected_type == "boolean" and not isinstance(value, bool):
                return f"Parâmetro '{key}' de '{name}' deve ser booleano."
            if expected_type == "integer" and (isinstance(value, bool) or not isinstance(value, int)):
                return f"Parâmetro '{key}' de '{name}' deve ser inteiro."

        return None

    async def execute(self, name: str, arguments: dict[str, Any]) -> tuple[dict[str, Any], bool]:
        """Executa uma tool pelo nome e retorna (resultado_dict, is_error)."""
        handlers = {
            "criar_item": self.criar_item,
            "listar_itens": self.listar_itens,
            "editar_item": self.editar_item,
            "concluir_item": self.concluir_item,
            "cancelar_item": self.cancelar_item,
            "adiar_lembrete": self.adiar_lembrete,
            "desfazer_ultima_acao": self.desfazer_ultima_acao,
            "listar_metas": self.listar_metas,
            "atualizar_meta": self.atualizar_meta,
            "ler_perfil": self.ler_perfil,
        }
        handler = handlers.get(name)
        if handler is None:
            return {"status": "error", "message": f"Tool desconhecida: '{name}'."}, True
        validation_err = self._validate_tool_arguments(name, arguments)
        if validation_err is not None:
            return {"status": "error", "message": f"Argumentos inválidos: {validation_err}"}, True
        try:
            result = await handler(**arguments)
            is_err = result.get("status") == "error"
            return result, is_err
        except TypeError as exc:
            return {"status": "error", "message": f"Argumentos inválidos para '{name}': {exc}"}, True
