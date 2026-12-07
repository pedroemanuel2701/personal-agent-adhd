"""Repositório SQLite para estado operacional do Pharos.

Armazena:
- sent_alerts: controle de alertas enviados indexados por block_id
- snooze_until: adiamentos ativos e contagem de adiamentos por block_id
- last_alert: último alerta enviado (base para atalhos curtos na Fase 2)
- undo_log: trilha de auditoria e desfazer validado por block_id (RF-ITM-12, RF-INT-05)
- conversation_history: janela curta de contexto conversacional (RF-CON-03)
- processed_messages: deduplicação de eventos do canal por 7 dias (RNF-CAN-03)
- sent_rituals: controle diário de rituais enviados (RF-RIT-01/02/04)
- unconfirmed_items: itens não confirmados após teto de tentativas (RF-LEM-05)
- pending_retries: fila persistente de retries com backoff (RNF-DIS-05)
- pending_confirmations: confirmações pendentes (paliativo boleto RF-REC-05, desambiguação RF-LEM-03)
- runtime_meta: metadados operacionais (último tick do scheduler, alertas de erro)
- llm_usage_daily: contador diário de chamadas de IA (RNF-SEG-07, RNF-CUS-01)
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from app.config import TZ_SP, now_sp
from app.models import UndoRecord

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS sent_alerts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    block_id TEXT NOT NULL,
    stage TEXT NOT NULL,
    sent_at TEXT NOT NULL,
    acknowledged_at TEXT,
    UNIQUE(block_id, stage)
);

CREATE TABLE IF NOT EXISTS snooze_until (
    block_id TEXT PRIMARY KEY,
    until_at TEXT NOT NULL,
    snooze_count INTEGER NOT NULL DEFAULT 1,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS last_alert (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    block_id TEXT NOT NULL,
    stage TEXT NOT NULL,
    sent_at TEXT NOT NULL,
    resolved_at TEXT
);

CREATE TABLE IF NOT EXISTS undo_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    file_name TEXT NOT NULL,
    block_id TEXT NOT NULL,
    operation TEXT NOT NULL,
    previous_line TEXT,
    new_line TEXT NOT NULL,
    created_at TEXT NOT NULL,
    undone_at TEXT
);

CREATE TABLE IF NOT EXISTS conversation_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    role TEXT NOT NULL,
    content TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS processed_messages (
    message_id TEXT PRIMARY KEY,
    channel TEXT NOT NULL,
    processed_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sent_rituals (
    ritual_type TEXT NOT NULL,
    ritual_date TEXT NOT NULL,
    sent_at TEXT NOT NULL,
    PRIMARY KEY (ritual_type, ritual_date)
);

CREATE TABLE IF NOT EXISTS unconfirmed_items (
    block_id TEXT PRIMARY KEY,
    marked_at TEXT NOT NULL,
    reason TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS pending_retries (
    retry_key TEXT PRIMARY KEY,
    payload_json TEXT NOT NULL,
    attempt_count INTEGER NOT NULL DEFAULT 0,
    next_attempt_at TEXT NOT NULL,
    created_at TEXT NOT NULL,
    last_error TEXT
);

CREATE TABLE IF NOT EXISTS pending_confirmations (
    kind TEXT PRIMARY KEY,
    payload_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS runtime_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS llm_usage_daily (
    usage_date TEXT PRIMARY KEY,
    call_count INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL
);
"""


def _normalize_dt(dt: datetime | None) -> datetime:
    target = dt or now_sp()
    if target.tzinfo is None:
        return target.replace(tzinfo=TZ_SP)
    return target.astimezone(TZ_SP)


def _to_iso(dt: datetime | None) -> str:
    return _normalize_dt(dt).isoformat()


def _from_iso(raw: str) -> datetime:
    dt = datetime.fromisoformat(raw)
    return dt.astimezone(TZ_SP) if dt.tzinfo else dt.replace(tzinfo=TZ_SP)


class StateRepository:
    """Persistência operacional em SQLite."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.db_path, timeout=5.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.executescript(_SCHEMA_SQL)

    def health_check(self) -> bool:
        """Verifica se o SQLite está acessível e íntegro (RNF-OBS-03)."""
        with self._connect() as conn:
            row = conn.execute("SELECT 1").fetchone()
        return row is not None and int(row[0]) == 1

    # -------------------------------------------------------------------------
    # undo_log (RF-ITM-12, RF-INT-05)
    # -------------------------------------------------------------------------

    def record_undo(
        self,
        *,
        file_name: str,
        block_id: str,
        operation: str,
        previous_line: str | None,
        new_line: str,
        now: datetime | None = None,
    ) -> UndoRecord:
        ts = _to_iso(now)
        with self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO undo_log (file_name, block_id, operation, previous_line, new_line, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (file_name, block_id, operation, previous_line, new_line, ts),
            )
            record_id = int(cur.lastrowid)
        return UndoRecord(
            id=record_id,
            file_name=file_name,
            block_id=block_id,
            operation=operation,
            previous_line=previous_line,
            new_line=new_line,
            created_at=_from_iso(ts),
        )

    def get_latest_undo(self) -> UndoRecord | None:
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT id, file_name, block_id, operation, previous_line, new_line, created_at
                FROM undo_log
                WHERE undone_at IS NULL
                ORDER BY id DESC
                LIMIT 1
                """
            ).fetchone()
        if row is None:
            return None
        return UndoRecord(
            id=int(row["id"]),
            file_name=str(row["file_name"]),
            block_id=str(row["block_id"]),
            operation=str(row["operation"]),
            previous_line=row["previous_line"],
            new_line=str(row["new_line"]),
            created_at=_from_iso(str(row["created_at"])),
        )

    def mark_undo_applied(self, record_id: int, now: datetime | None = None) -> None:
        with self._connect() as conn:
            conn.execute(
                "UPDATE undo_log SET undone_at = ? WHERE id = ?",
                (_to_iso(now), record_id),
            )

    # -------------------------------------------------------------------------
    # snooze_until (RF-ITM-09, RF-LEM-04, RF-LEM-10)
    # -------------------------------------------------------------------------

    def set_snooze(
        self,
        block_id: str,
        until_at: datetime,
        now: datetime | None = None,
    ) -> int:
        """Define/atualiza o adiamento de um item e retorna a contagem acumulada."""
        until_iso = _to_iso(until_at)
        now_iso = _to_iso(now)
        with self._connect() as conn:
            row = conn.execute(
                "SELECT snooze_count FROM snooze_until WHERE block_id = ?",
                (block_id,),
            ).fetchone()
            new_count = (int(row["snooze_count"]) + 1) if row else 1
            conn.execute(
                """
                INSERT INTO snooze_until (block_id, until_at, snooze_count, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(block_id) DO UPDATE SET
                    until_at = excluded.until_at,
                    snooze_count = excluded.snooze_count,
                    updated_at = excluded.updated_at
                """,
                (block_id, until_iso, new_count, now_iso),
            )
        return new_count

    def get_snooze(self, block_id: str) -> tuple[datetime, int] | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT until_at, snooze_count FROM snooze_until WHERE block_id = ?",
                (block_id,),
            ).fetchone()
        if row is None:
            return None
        return _from_iso(str(row["until_at"])), int(row["snooze_count"])

    def get_all_snoozes(self) -> dict[str, tuple[datetime, int]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT block_id, until_at, snooze_count FROM snooze_until"
            ).fetchall()
        return {
            str(row["block_id"]): (_from_iso(str(row["until_at"])), int(row["snooze_count"]))
            for row in rows
        }

    def clear_snooze(self, block_id: str) -> None:
        with self._connect() as conn:
            conn.execute("DELETE FROM snooze_until WHERE block_id = ?", (block_id,))

    # -------------------------------------------------------------------------
    # sent_alerts & last_alert (RF-LEM-02, RF-LEM-03, RF-LEM-07)
    # -------------------------------------------------------------------------

    def record_sent_alert(
        self,
        block_id: str,
        stage: str,
        now: datetime | None = None,
    ) -> None:
        """Registra um alerta enviado (chamar SOMENTE após envio bem-sucedido)."""
        ts = _to_iso(now)
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR IGNORE INTO sent_alerts (block_id, stage, sent_at)
                VALUES (?, ?, ?)
                """,
                (block_id, stage, ts),
            )
            conn.execute(
                """
                INSERT INTO last_alert (block_id, stage, sent_at)
                VALUES (?, ?, ?)
                """,
                (block_id, stage, ts),
            )

    def has_sent_alert(self, block_id: str, stage: str) -> bool:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT 1 FROM sent_alerts WHERE block_id = ? AND stage = ?",
                (block_id, stage),
            ).fetchone()
        return row is not None

    def get_all_sent_alerts(self) -> dict[tuple[str, str], tuple[datetime, datetime | None]]:
        """Retorna snapshot de sent_alerts: (block_id, stage) -> (sent_at, acknowledged_at)."""
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT block_id, stage, sent_at, acknowledged_at FROM sent_alerts"
            ).fetchall()
        result: dict[tuple[str, str], tuple[datetime, datetime | None]] = {}
        for row in rows:
            ack = _from_iso(str(row["acknowledged_at"])) if row["acknowledged_at"] else None
            result[(str(row["block_id"]), str(row["stage"]))] = (_from_iso(str(row["sent_at"])), ack)
        return result

    def acknowledge_alert(
        self,
        block_id: str,
        *,
        stage: str | None = None,
        now: datetime | None = None,
    ) -> int:
        """Registra ciência ('ok'/'vi') para encerrar cobrança mantendo item pendente (RF-LEM-02)."""
        ts = _to_iso(now)
        with self._connect() as conn:
            if stage:
                cur = conn.execute(
                    """
                    UPDATE sent_alerts
                    SET acknowledged_at = ?
                    WHERE block_id = ? AND stage = ? AND acknowledged_at IS NULL
                    """,
                    (ts, block_id, stage),
                )
            else:
                cur = conn.execute(
                    """
                    UPDATE sent_alerts
                    SET acknowledged_at = ?
                    WHERE block_id = ? AND acknowledged_at IS NULL
                    """,
                    (ts, block_id),
                )
            conn.execute(
                "UPDATE last_alert SET resolved_at = ? WHERE block_id = ? AND resolved_at IS NULL",
                (ts, block_id),
            )
            conn.execute("DELETE FROM unconfirmed_items WHERE block_id = ?", (block_id,))
            return cur.rowcount

    def get_unresolved_alerts(
        self,
        *,
        now: datetime | None = None,
        within_hours: float | None = 2.0,
    ) -> list[dict[str, Any]]:
        """Retorna alertas não resolvidos (deduplicados por block_id, mais recente primeiro)."""
        ref = _normalize_dt(now)
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT id, block_id, stage, sent_at
                FROM last_alert
                WHERE resolved_at IS NULL
                ORDER BY id DESC
                """
            ).fetchall()

        seen: set[str] = set()
        alerts: list[dict[str, Any]] = []
        for row in rows:
            bid = str(row["block_id"])
            if bid in seen:
                continue
            sent_at = _from_iso(str(row["sent_at"]))
            age_seconds = (ref - sent_at).total_seconds()
            if within_hours is not None and age_seconds > within_hours * 3600:
                continue
            seen.add(bid)
            alerts.append(
                {
                    "id": int(row["id"]),
                    "block_id": bid,
                    "stage": str(row["stage"]),
                    "sent_at": sent_at,
                    "age_seconds": age_seconds,
                }
            )
        return alerts

    def clear_alerts_for_item(self, block_id: str, now: datetime | None = None) -> None:
        ts = _to_iso(now)
        with self._connect() as conn:
            conn.execute("DELETE FROM snooze_until WHERE block_id = ?", (block_id,))
            conn.execute("DELETE FROM unconfirmed_items WHERE block_id = ?", (block_id,))
            conn.execute(
                "UPDATE last_alert SET resolved_at = ? WHERE block_id = ? AND resolved_at IS NULL",
                (ts, block_id),
            )

    def reset_schedule_alerts(self, block_id: str) -> None:
        with self._connect() as conn:
            conn.execute("DELETE FROM sent_alerts WHERE block_id = ?", (block_id,))
            conn.execute("DELETE FROM snooze_until WHERE block_id = ?", (block_id,))
            conn.execute("DELETE FROM unconfirmed_items WHERE block_id = ?", (block_id,))

    # -------------------------------------------------------------------------
    # unconfirmed_items (RF-LEM-05)
    # -------------------------------------------------------------------------

    def mark_unconfirmed(
        self,
        block_id: str,
        *,
        reason: str = "sem_resposta",
        now: datetime | None = None,
    ) -> None:
        ts = _to_iso(now)
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO unconfirmed_items (block_id, marked_at, reason)
                VALUES (?, ?, ?)
                ON CONFLICT(block_id) DO UPDATE SET
                    marked_at = excluded.marked_at,
                    reason = excluded.reason
                """,
                (block_id, ts, reason),
            )

    def clear_unconfirmed(self, block_id: str) -> None:
        with self._connect() as conn:
            conn.execute("DELETE FROM unconfirmed_items WHERE block_id = ?", (block_id,))

    def get_unconfirmed_block_ids(self) -> set[str]:
        with self._connect() as conn:
            rows = conn.execute("SELECT block_id FROM unconfirmed_items").fetchall()
        return {str(row["block_id"]) for row in rows}

    # -------------------------------------------------------------------------
    # sent_rituals (RF-RIT-01, RF-RIT-02, RF-RIT-04)
    # -------------------------------------------------------------------------

    def has_sent_ritual(self, ritual_type: str, ritual_date: date) -> bool:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT 1 FROM sent_rituals WHERE ritual_type = ? AND ritual_date = ?",
                (ritual_type, ritual_date.isoformat()),
            ).fetchone()
        return row is not None

    def record_sent_ritual(
        self,
        ritual_type: str,
        ritual_date: date,
        now: datetime | None = None,
    ) -> None:
        ts = _to_iso(now)
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR IGNORE INTO sent_rituals (ritual_type, ritual_date, sent_at)
                VALUES (?, ?, ?)
                """,
                (ritual_type, ritual_date.isoformat(), ts),
            )

    def get_sent_rituals_for_date(self, ritual_date: date) -> set[str]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT ritual_type FROM sent_rituals WHERE ritual_date = ?",
                (ritual_date.isoformat(),),
            ).fetchall()
        return {str(row["ritual_type"]) for row in rows}

    # -------------------------------------------------------------------------
    # processed_messages (deduplicação 7 dias — RNF-CAN-03)
    # -------------------------------------------------------------------------

    def mark_message_processed(
        self,
        message_id: str,
        *,
        channel: str = "telegram",
        now: datetime | None = None,
    ) -> bool:
        """Registra message_id atomicamente; retorna True se novo, False se duplicado."""
        ts = _to_iso(now)
        with self._connect() as conn:
            cur = conn.execute(
                """
                INSERT OR IGNORE INTO processed_messages (message_id, channel, processed_at)
                VALUES (?, ?, ?)
                """,
                (message_id, channel, ts),
            )
            return cur.rowcount == 1

    def is_message_processed(self, message_id: str) -> bool:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT 1 FROM processed_messages WHERE message_id = ?",
                (message_id,),
            ).fetchone()
        return row is not None

    # -------------------------------------------------------------------------
    # pending_retries (backoff em falha do canal — RNF-DIS-05)
    # -------------------------------------------------------------------------

    def upsert_retry(
        self,
        *,
        retry_key: str,
        payload: dict[str, Any],
        attempt_count: int,
        next_attempt_at: datetime,
        last_error: str | None = None,
        now: datetime | None = None,
    ) -> None:
        now_iso = _to_iso(now)
        next_iso = _to_iso(next_attempt_at)
        payload_json = json.dumps(payload, ensure_ascii=False)
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO pending_retries (retry_key, payload_json, attempt_count, next_attempt_at, created_at, last_error)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(retry_key) DO UPDATE SET
                    payload_json = excluded.payload_json,
                    attempt_count = excluded.attempt_count,
                    next_attempt_at = excluded.next_attempt_at,
                    last_error = excluded.last_error
                """,
                (retry_key, payload_json, attempt_count, next_iso, now_iso, last_error),
            )

    def get_all_retries(self) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT retry_key, payload_json, attempt_count, next_attempt_at, created_at, last_error
                FROM pending_retries
                ORDER BY created_at ASC
                """
            ).fetchall()
        return [
            {
                "retry_key": str(row["retry_key"]),
                "payload": json.loads(str(row["payload_json"])),
                "attempt_count": int(row["attempt_count"]),
                "next_attempt_at": _from_iso(str(row["next_attempt_at"])),
                "created_at": _from_iso(str(row["created_at"])),
                "last_error": row["last_error"],
            }
            for row in rows
        ]

    def delete_retry(self, retry_key: str) -> None:
        with self._connect() as conn:
            conn.execute("DELETE FROM pending_retries WHERE retry_key = ?", (retry_key,))

    # -------------------------------------------------------------------------
    # pending_confirmations (paliativo boleto RF-REC-05, desambiguação RF-LEM-03)
    # -------------------------------------------------------------------------

    def set_pending_confirmation(
        self,
        kind: str,
        payload: dict[str, Any],
        *,
        expires_at: datetime,
        now: datetime | None = None,
    ) -> None:
        now_iso = _to_iso(now)
        exp_iso = _to_iso(expires_at)
        payload_json = json.dumps(payload, ensure_ascii=False)
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO pending_confirmations (kind, payload_json, created_at, expires_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(kind) DO UPDATE SET
                    payload_json = excluded.payload_json,
                    created_at = excluded.created_at,
                    expires_at = excluded.expires_at
                """,
                (kind, payload_json, now_iso, exp_iso),
            )

    def get_pending_confirmation(
        self,
        kind: str,
        *,
        now: datetime | None = None,
    ) -> dict[str, Any] | None:
        ref = _normalize_dt(now)
        with self._connect() as conn:
            row = conn.execute(
                "SELECT payload_json, expires_at FROM pending_confirmations WHERE kind = ?",
                (kind,),
            ).fetchone()
            if row is None:
                return None
            expires_at = _from_iso(str(row["expires_at"]))
            if expires_at < ref:
                conn.execute("DELETE FROM pending_confirmations WHERE kind = ?", (kind,))
                return None
            return json.loads(str(row["payload_json"]))

    def clear_pending_confirmation(self, kind: str) -> None:
        with self._connect() as conn:
            conn.execute("DELETE FROM pending_confirmations WHERE kind = ?", (kind,))

    # -------------------------------------------------------------------------
    # runtime_meta & llm_usage_daily (RNF-OBS-03, RNF-SEG-07, RNF-CUS-01)
    # -------------------------------------------------------------------------

    def set_meta(self, key: str, value: str, now: datetime | None = None) -> None:
        ts = _to_iso(now)
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO runtime_meta (key, value, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET
                    value = excluded.value,
                    updated_at = excluded.updated_at
                """,
                (key, value, ts),
            )

    def get_meta(self, key: str) -> str | None:
        with self._connect() as conn:
            row = conn.execute("SELECT value FROM runtime_meta WHERE key = ?", (key,)).fetchone()
        return str(row["value"]) if row else None

    def get_last_scheduler_tick(self) -> datetime | None:
        raw = self.get_meta("last_scheduler_tick")
        return _from_iso(raw) if raw else None

    def set_last_scheduler_tick(self, now: datetime) -> None:
        self.set_meta("last_scheduler_tick", _to_iso(now), now=now)

    def increment_llm_calls(self, now: datetime | None = None) -> int:
        ref = _normalize_dt(now)
        day_key = ref.date().isoformat()
        ts = ref.isoformat()
        with self._connect() as conn:
            row = conn.execute(
                "SELECT call_count FROM llm_usage_daily WHERE usage_date = ?",
                (day_key,),
            ).fetchone()
            new_count = (int(row["call_count"]) + 1) if row else 1
            conn.execute(
                """
                INSERT INTO llm_usage_daily (usage_date, call_count, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(usage_date) DO UPDATE SET
                    call_count = excluded.call_count,
                    updated_at = excluded.updated_at
                """,
                (day_key, new_count, ts),
            )
        return new_count

    def get_llm_calls_today(self, now: datetime | None = None) -> int:
        ref = _normalize_dt(now)
        day_key = ref.date().isoformat()
        with self._connect() as conn:
            row = conn.execute(
                "SELECT call_count FROM llm_usage_daily WHERE usage_date = ?",
                (day_key,),
            ).fetchone()
        return int(row["call_count"]) if row else 0

    # -------------------------------------------------------------------------
    # conversation_history (janela curta — RF-CON-03)
    # -------------------------------------------------------------------------

    def append_message(
        self,
        role: str,
        content: str,
        *,
        max_messages: int = 15,
        now: datetime | None = None,
    ) -> None:
        ts = _to_iso(now)
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO conversation_history (role, content, created_at)
                VALUES (?, ?, ?)
                """,
                (role, content, ts),
            )
            conn.execute(
                """
                DELETE FROM conversation_history
                WHERE id NOT IN (
                    SELECT id FROM conversation_history
                    ORDER BY id DESC
                    LIMIT ?
                )
                """,
                (max_messages,),
            )

    def get_recent_messages(self, limit: int = 15) -> list[dict[str, str]]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT role, content, created_at
                FROM (
                    SELECT id, role, content, created_at
                    FROM conversation_history
                    ORDER BY id DESC
                    LIMIT ?
                )
                ORDER BY id ASC
                """,
                (limit,),
            ).fetchall()
        return [
            {
                "role": str(r["role"]),
                "content": str(r["content"]),
                "created_at": str(r["created_at"]),
            }
            for r in rows
        ]

    def clear_history(self) -> None:
        with self._connect() as conn:
            conn.execute("DELETE FROM conversation_history")

    # -------------------------------------------------------------------------
    # Retenção e limpeza automática (RNF-PRI-04, RNF-CAN-03)
    # -------------------------------------------------------------------------

    def prune_retention(
        self,
        *,
        now: datetime | None = None,
        dedup_days: int = 7,
        undo_days: int = 90,
    ) -> dict[str, int]:
        ref = _normalize_dt(now)
        dedup_cutoff = ref - timedelta(days=dedup_days)
        undo_cutoff = ref - timedelta(days=undo_days)
        deleted_dedup = 0
        deleted_undo = 0
        deleted_confirm = 0

        with self._connect() as conn:
            for row in conn.execute("SELECT message_id, processed_at FROM processed_messages").fetchall():
                if _from_iso(str(row["processed_at"])) < dedup_cutoff:
                    conn.execute(
                        "DELETE FROM processed_messages WHERE message_id = ?",
                        (row["message_id"],),
                    )
                    deleted_dedup += 1

            for row in conn.execute("SELECT id, created_at FROM undo_log").fetchall():
                if _from_iso(str(row["created_at"])) < undo_cutoff:
                    conn.execute("DELETE FROM undo_log WHERE id = ?", (row["id"],))
                    deleted_undo += 1

            for row in conn.execute("SELECT kind, expires_at FROM pending_confirmations").fetchall():
                if _from_iso(str(row["expires_at"])) < ref:
                    conn.execute("DELETE FROM pending_confirmations WHERE kind = ?", (row["kind"],))
                    deleted_confirm += 1

        return {
            "processed_messages": deleted_dedup,
            "undo_log": deleted_undo,
            "pending_confirmations": deleted_confirm,
        }
