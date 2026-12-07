"""Orquestrador do Motor Proativo (APScheduler, instância única, enviar->registrar e retries)."""

from __future__ import annotations

import asyncio
import logging
import os
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from app.adapters.channel import ChannelDeliveryError, MessagingChannel
from app.agent.brain import AgentBrain
from app.config import TZ_SP, Settings, now_sp
from app.proactive.rituals import build_evening_checkin, build_morning_briefing
from app.proactive.rules import (
    AlertKind,
    AlertRecordRef,
    OutgoingAlert,
    evaluate_proactive_cycle,
)
from app.repositories.markdown_repo import MarkdownRepository
from app.repositories.state_repo import StateRepository

logger = logging.getLogger(__name__)

# Backoff crescente em falha do canal: 30 s, 2 min, 10 min (RNF-DIS-05)
RETRY_BACKOFF_SECONDS: tuple[int, ...] = (30, 120, 600)
AGENDA_CORRUPT_ALERT_COOLDOWN_MINUTES = 60


class InstanceLock:
    """Lock exclusivo de arquivo para garantir instância única do agendador (RNF-DIS-03)."""

    def __init__(self, lock_path: Path) -> None:
        self.lock_path = Path(lock_path)
        self._fd: int | None = None

    def acquire(self) -> bool:
        """Tenta adquirir lock exclusivo sem bloquear; retorna False se outra instância já detém."""
        self.lock_path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(str(self.lock_path), os.O_CREAT | os.O_RDWR)
        try:
            if os.name == "nt":
                import msvcrt

                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self._fd = fd
            return True
        except OSError:
            os.close(fd)
            return False

    def release(self) -> None:
        """Libera o lock exclusivo ao encerrar."""
        if self._fd is None:
            return
        fd = self._fd
        self._fd = None
        try:
            if os.name == "nt":
                import msvcrt

                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(fd, fcntl.LOCK_UN)
        except OSError:
            pass
        finally:
            try:
                os.close(fd)
            except OSError:
                pass


@dataclass
class CycleRunSummary:
    """Resumo operacional de um ciclo do scheduler (sem PII)."""

    skipped_overlap: bool = False
    agenda_corrupted: bool = False
    alerts_sent: int = 0
    alerts_failed: int = 0
    retries_succeeded: int = 0
    ritual_sent: str | None = None
    newly_unconfirmed: int = 0


class ProactiveOrchestrator:
    """Executa ciclos do motor proativo respeitando enviar->registrar, retries e não-sobreposição."""

    def __init__(
        self,
        *,
        settings: Settings,
        markdown_repo: MarkdownRepository,
        state_repo: StateRepository,
        channel: MessagingChannel,
        brain: AgentBrain | None = None,
        clock: Callable[[], datetime] = now_sp,
    ) -> None:
        self.settings = settings
        self.markdown_repo = markdown_repo
        self.state_repo = state_repo
        self.channel = channel
        self.brain = brain
        self._clock = clock
        self._cycle_lock = asyncio.Lock()

    def _now(self) -> datetime:
        dt = self._clock()
        return dt.astimezone(TZ_SP) if dt.tzinfo else dt.replace(tzinfo=TZ_SP)

    def _recipient_id(self) -> str:
        if self.settings.active_channel == "whatsapp" and self.settings.allowed_user_phone:
            return self.settings.allowed_user_phone.strip()
        if self.settings.allowed_telegram_user_id:
            return self.settings.allowed_telegram_user_id.strip()
        return "local-user"

    async def run_cycle(self) -> CycleRunSummary:
        """Executa um ciclo completo de checagem sem sobreposição (RNF-DES-03)."""
        if self._cycle_lock.locked():
            logger.warning(
                "scheduler_cycle_skipped",
                extra={"status": "skipped", "reason": "previous_cycle_still_running"},
            )
            return CycleRunSummary(skipped_overlap=True)

        async with self._cycle_lock:
            return await self._run_cycle_locked()

    async def _run_cycle_locked(self) -> CycleRunSummary:
        now = self._now()
        summary = CycleRunSummary()
        recipient = self._recipient_id()

        try:
            agenda_res = await self.markdown_repo.read_agenda(auto_assign_ids=True)
        except (UnicodeDecodeError, OSError) as exc:
            summary.agenda_corrupted = True
            logger.error(
                "agenda_unreadable",
                extra={"status": "failed", "reason": type(exc).__name__},
            )
            await self._notify_agenda_corrupted(recipient, now)
            self.state_repo.set_last_scheduler_tick(now)
            return summary

        profile_res = await self.markdown_repo.read_profile()
        goals_res = await self.markdown_repo.read_goals(auto_assign_ids=True)

        exhausted_summaries, exhausted_records, retries_ok = await self._process_pending_retries(
            recipient=recipient,
            now=now,
        )
        summary.retries_succeeded = retries_ok

        sent_alerts = self.state_repo.get_all_sent_alerts()
        # Evita re-disparo imediato de alertas que já estão em backoff na fila de retries
        # ou recém-promovidos para recuperação consolidada (RNF-DIS-05)
        eval_sent_alerts = dict(sent_alerts)
        for entry in self.state_repo.get_all_retries():
            for rec in entry["payload"].get("records", []):
                pair = (str(rec["block_id"]), str(rec["stage"]))
                eval_sent_alerts.setdefault(pair, (now, None))
        for rec_ref in exhausted_records:
            eval_sent_alerts.setdefault((rec_ref.block_id, rec_ref.stage), (now, None))

        snoozes = self.state_repo.get_all_snoozes()
        unconfirmed_ids = self.state_repo.get_unconfirmed_block_ids()
        sent_rituals_today = self.state_repo.get_sent_rituals_for_date(now.date())
        last_tick = self.state_repo.get_last_scheduler_tick()

        decision = evaluate_proactive_cycle(
            items=agenda_res.items,
            profile=profile_res.profile,
            now=now,
            sent_alerts=eval_sent_alerts,
            snoozes=snoozes,
            unconfirmed_ids=unconfirmed_ids,
            sent_rituals_today=sent_rituals_today,
            last_tick=last_tick,
            exhausted_retry_summaries=exhausted_summaries,
        )

        for bid in decision.newly_unconfirmed:
            self.state_repo.mark_unconfirmed(bid, reason="sem_resposta_apos_2_tentativas", now=now)
            unconfirmed_ids.add(bid)
            summary.newly_unconfirmed += 1
            logger.info(
                "item_marked_unconfirmed",
                extra={"block_id": bid, "status": "unconfirmed"},
            )

        alerts_to_send = list(decision.alerts)
        if decision.due_ritual == "briefing" and decision.unify_briefing_with_recovery:
            recovery_alert = next(
                (a for a in alerts_to_send if a.kind == AlertKind.RECOVERY),
                None,
            )
            if recovery_alert is not None:
                alerts_to_send = [a for a in alerts_to_send if a is not recovery_alert]

            briefing_text = await self._render_briefing(
                now=now,
                agenda_res=agenda_res,
                goals_res=goals_res,
                profile_res=profile_res,
                unconfirmed_ids=unconfirmed_ids,
                recovery_prefix=recovery_alert.text if recovery_alert else None,
            )
            merged_records = (
                list(recovery_alert.records) if recovery_alert else []
            ) + exhausted_records
            sent_ok = await self._send_and_record_briefing_with_records(
                recipient=recipient,
                text=briefing_text,
                records=merged_records,
                now=now,
            )
            if sent_ok:
                summary.ritual_sent = "briefing"
                summary.alerts_sent += 1 if recovery_alert else 0
            else:
                summary.alerts_failed += 1
            due_ritual_remaining: str | None = None
        else:
            due_ritual_remaining = decision.due_ritual

        for alert in alerts_to_send:
            extra_recs = exhausted_records if alert.kind == AlertKind.RECOVERY else []
            ok = await self._deliver_alert(
                recipient=recipient,
                alert=alert,
                extra_records=extra_recs,
                now=now,
            )
            if ok:
                summary.alerts_sent += 1
                if alert.kind == AlertKind.RECOVERY:
                    exhausted_records = []
            else:
                summary.alerts_failed += 1

        if due_ritual_remaining == "briefing":
            briefing_text = await self._render_briefing(
                now=now,
                agenda_res=agenda_res,
                goals_res=goals_res,
                profile_res=profile_res,
                unconfirmed_ids=unconfirmed_ids,
            )
            if await self._deliver_ritual(
                recipient=recipient,
                ritual_type="briefing",
                text=briefing_text,
                now=now,
            ):
                summary.ritual_sent = "briefing"
            else:
                summary.alerts_failed += 1
        elif due_ritual_remaining == "checkin":
            checkin_text = await self._render_checkin(
                now=now,
                agenda_res=agenda_res,
            )
            if await self._deliver_ritual(
                recipient=recipient,
                ritual_type="checkin",
                text=checkin_text,
                now=now,
            ):
                summary.ritual_sent = "checkin"
            else:
                summary.alerts_failed += 1

        self.state_repo.set_last_scheduler_tick(now)
        self._maybe_prune_retention(now)
        return summary

    async def _render_briefing(
        self,
        *,
        now: datetime,
        agenda_res: Any,
        goals_res: Any,
        profile_res: Any,
        unconfirmed_ids: set[str],
        recovery_prefix: str | None = None,
    ) -> str:
        all_errors = [*agenda_res.errors, *goals_res.errors, *profile_res.errors]
        all_warnings = [*agenda_res.warnings, *goals_res.warnings, *profile_res.warnings]
        all_conflicts = sorted(
            set(agenda_res.sync_conflicts)
            | set(goals_res.sync_conflicts)
            | set(profile_res.sync_conflicts)
        )
        deterministic = build_morning_briefing(
            now=now,
            items=agenda_res.items,
            goals=goals_res.goals,
            unconfirmed_ids=unconfirmed_ids,
            parse_errors=all_errors,
            parse_warnings=all_warnings,
            sync_conflicts=all_conflicts,
            recovery_prefix=recovery_prefix,
        )
        if self.brain is not None and self.settings.use_llm_for_rituals:
            return await self.brain.polish_ritual_text(deterministic, ritual_type="briefing")
        return deterministic

    async def _render_checkin(self, *, now: datetime, agenda_res: Any) -> str:
        deterministic = build_evening_checkin(
            now=now,
            items=agenda_res.items,
            parse_errors=agenda_res.errors,
            sync_conflicts=agenda_res.sync_conflicts,
        )
        if self.brain is not None and self.settings.use_llm_for_rituals:
            return await self.brain.polish_ritual_text(deterministic, ritual_type="checkin")
        return deterministic

    async def _notify_agenda_corrupted(self, recipient: str, now: datetime) -> None:
        last_raw = self.state_repo.get_meta("last_agenda_corrupt_notified_at")
        if last_raw:
            last_dt = datetime.fromisoformat(last_raw)
            if (now - last_dt) < timedelta(minutes=AGENDA_CORRUPT_ALERT_COOLDOWN_MINUTES):
                return
        msg = (
            "⚠️ *Atenção:* não consegui ler o arquivo agenda.md (ilegível ou corrompido). "
            "Não fiz nenhuma alteração nele. Verifique o arquivo ou restaure um backup."
        )
        try:
            await self.channel.send_text(
                recipient,
                msg,
                is_proactive=True,
                correlation_id="system:agenda_corrupted",
            )
            self.state_repo.set_meta("last_agenda_corrupt_notified_at", now.isoformat(), now=now)
        except Exception as exc:
            logger.error(
                "agenda_corrupted_notify_failed",
                extra={"status": "failed", "reason": type(exc).__name__},
            )

    def _record_alert_refs(self, refs: list[AlertRecordRef], now: datetime) -> None:
        for ref in refs:
            self.state_repo.record_sent_alert(ref.block_id, ref.stage, now=now)
            if ref.clear_snooze:
                self.state_repo.clear_snooze(ref.block_id)

    async def _deliver_alert(
        self,
        *,
        recipient: str,
        alert: OutgoingAlert,
        extra_records: list[AlertRecordRef],
        now: datetime,
    ) -> bool:
        all_records = [*alert.records, *extra_records]
        try:
            await self.channel.send_text(
                recipient,
                alert.text,
                is_proactive=True,
                correlation_id=alert.correlation_id,
            )
        except ChannelDeliveryError as exc:
            logger.warning(
                "alert_delivery_failed",
                extra={
                    "correlation_id": alert.correlation_id,
                    "status": "failed",
                    "reason": type(exc).__name__,
                },
            )
            self._enqueue_retry(
                retry_key=alert.correlation_id,
                payload={
                    "kind": "alert",
                    "text": alert.text,
                    "correlation_id": alert.correlation_id,
                    "summary": alert.text.splitlines()[0][:80],
                    "records": [
                        {
                            "block_id": r.block_id,
                            "stage": r.stage,
                            "clear_snooze": r.clear_snooze,
                        }
                        for r in all_records
                    ],
                },
                attempt_count=1,
                now=now,
                error=str(exc),
            )
            return False

        self._record_alert_refs(all_records, now)
        logger.info(
            "alert_delivered",
            extra={
                "correlation_id": alert.correlation_id,
                "status": "sent",
                "block_id": all_records[0].block_id if len(all_records) == 1 else None,
                "stage": all_records[0].stage if len(all_records) == 1 else alert.kind.value,
            },
        )
        return True

    async def _send_and_record_briefing_with_records(
        self,
        *,
        recipient: str,
        text: str,
        records: list[AlertRecordRef],
        now: datetime,
    ) -> bool:
        corr = f"ritual:briefing_recovery:{now.date().isoformat()}"
        try:
            await self.channel.send_text(
                recipient,
                text,
                is_proactive=True,
                correlation_id=corr,
            )
        except ChannelDeliveryError as exc:
            logger.warning(
                "briefing_recovery_failed",
                extra={"correlation_id": corr, "status": "failed", "reason": type(exc).__name__},
            )
            self._enqueue_retry(
                retry_key=corr,
                payload={
                    "kind": "ritual",
                    "ritual_type": "briefing",
                    "ritual_date": now.date().isoformat(),
                    "text": text,
                    "correlation_id": corr,
                    "summary": "Briefing matinal + recuperação",
                    "records": [
                        {
                            "block_id": r.block_id,
                            "stage": r.stage,
                            "clear_snooze": r.clear_snooze,
                        }
                        for r in records
                    ],
                },
                attempt_count=1,
                now=now,
                error=str(exc),
            )
            return False

        self._record_alert_refs(records, now)
        self.state_repo.record_sent_ritual("briefing", now.date(), now=now)
        logger.info(
            "ritual_delivered",
            extra={"correlation_id": corr, "ritual_type": "briefing", "status": "sent"},
        )
        return True

    async def _deliver_ritual(
        self,
        *,
        recipient: str,
        ritual_type: str,
        text: str,
        now: datetime,
    ) -> bool:
        corr = f"ritual:{ritual_type}:{now.date().isoformat()}"
        try:
            await self.channel.send_text(
                recipient,
                text,
                is_proactive=True,
                correlation_id=corr,
            )
        except ChannelDeliveryError as exc:
            logger.warning(
                "ritual_delivery_failed",
                extra={
                    "correlation_id": corr,
                    "ritual_type": ritual_type,
                    "status": "failed",
                    "reason": type(exc).__name__,
                },
            )
            if ritual_type == "briefing":
                self._enqueue_retry(
                    retry_key=corr,
                    payload={
                        "kind": "ritual",
                        "ritual_type": ritual_type,
                        "ritual_date": now.date().isoformat(),
                        "text": text,
                        "correlation_id": corr,
                        "summary": "Briefing matinal",
                        "records": [],
                    },
                    attempt_count=1,
                    now=now,
                    error=str(exc),
                )
            return False

        self.state_repo.record_sent_ritual(ritual_type, now.date(), now=now)
        logger.info(
            "ritual_delivered",
            extra={"correlation_id": corr, "ritual_type": ritual_type, "status": "sent"},
        )
        return True

    def _enqueue_retry(
        self,
        *,
        retry_key: str,
        payload: dict[str, Any],
        attempt_count: int,
        now: datetime,
        error: str,
    ) -> None:
        idx = min(max(0, attempt_count - 1), len(RETRY_BACKOFF_SECONDS) - 1)
        next_at = now + timedelta(seconds=RETRY_BACKOFF_SECONDS[idx])
        self.state_repo.upsert_retry(
            retry_key=retry_key,
            payload=payload,
            attempt_count=attempt_count,
            next_attempt_at=next_at,
            last_error=error[:200],
            now=now,
        )

    async def _process_pending_retries(
        self,
        *,
        recipient: str,
        now: datetime,
    ) -> tuple[list[str], list[AlertRecordRef], int]:
        exhausted_summaries: list[str] = []
        exhausted_records: list[AlertRecordRef] = []
        succeeded = 0

        for entry in self.state_repo.get_all_retries():
            retry_key = str(entry["retry_key"])
            payload = dict(entry["payload"])
            attempt_count = int(entry["attempt_count"])
            next_attempt_at: datetime = entry["next_attempt_at"]

            if attempt_count > len(RETRY_BACKOFF_SECONDS):
                exhausted_summaries.append(str(payload.get("summary") or "Alerta retido"))
                for rec in payload.get("records", []):
                    exhausted_records.append(
                        AlertRecordRef(
                            block_id=str(rec["block_id"]),
                            stage=str(rec["stage"]),
                            clear_snooze=bool(rec.get("clear_snooze", False)),
                        )
                    )
                self.state_repo.delete_retry(retry_key)
                continue

            if next_attempt_at > now:
                continue

            corr = str(payload.get("correlation_id") or retry_key)
            try:
                await self.channel.send_text(
                    recipient,
                    str(payload["text"]),
                    is_proactive=True,
                    correlation_id=corr,
                )
            except ChannelDeliveryError as exc:
                next_attempt = attempt_count + 1
                if next_attempt > len(RETRY_BACKOFF_SECONDS):
                    self.state_repo.upsert_retry(
                        retry_key=retry_key,
                        payload=payload,
                        attempt_count=next_attempt,
                        next_attempt_at=now,
                        last_error=str(exc)[:200],
                        now=now,
                    )
                else:
                    self._enqueue_retry(
                        retry_key=retry_key,
                        payload=payload,
                        attempt_count=next_attempt,
                        now=now,
                        error=str(exc),
                    )
                logger.warning(
                    "retry_delivery_failed",
                    extra={
                        "correlation_id": corr,
                        "attempt": attempt_count,
                        "status": "failed",
                        "reason": type(exc).__name__,
                    },
                )
                continue

            recs = [
                AlertRecordRef(
                    block_id=str(rec["block_id"]),
                    stage=str(rec["stage"]),
                    clear_snooze=bool(rec.get("clear_snooze", False)),
                )
                for rec in payload.get("records", [])
            ]
            self._record_alert_refs(recs, now)
            if payload.get("kind") == "ritual" and payload.get("ritual_type") and payload.get("ritual_date"):
                self.state_repo.record_sent_ritual(
                    str(payload["ritual_type"]),
                    datetime.fromisoformat(str(payload["ritual_date"])).date()
                    if "T" in str(payload["ritual_date"])
                    else datetime.strptime(str(payload["ritual_date"]), "%Y-%m-%d").date(),
                    now=now,
                )
            self.state_repo.delete_retry(retry_key)
            succeeded += 1
            logger.info(
                "retry_delivered",
                extra={"correlation_id": corr, "attempt": attempt_count, "status": "sent"},
            )

        return exhausted_summaries, exhausted_records, succeeded

    def _maybe_prune_retention(self, now: datetime) -> None:
        today_str = now.date().isoformat()
        if self.state_repo.get_meta("last_retention_prune_date") == today_str:
            return
        pruned = self.state_repo.prune_retention(now=now, dedup_days=7, undo_days=90)
        self.state_repo.set_meta("last_retention_prune_date", today_str, now=now)
        logger.info("retention_pruned", extra={"status": "ok", "reason": str(pruned)})
