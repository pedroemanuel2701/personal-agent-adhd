"""Repositório SQLite para estado operacional do Life Agent.

Armazena:
- sent_alerts: controle de alertas enviados indexados por block_id
- snooze_until: adiamentos ativos e contagem de adiamentos por block_id
- last_alert: último alerta enviado (base para atalhos curtos na Fase 2)
- undo_log: trilha de auditoria e desfazer validado por block_id (RF-ITM-12, RF-INT-05)
- conversation_history: janela curta de contexto conversacional (RF-CON-03)
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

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
"""


def _to_iso(dt: datetime | None) -> str:
    target = dt or now_sp()
    if target.tzinfo is None:
        target = target.replace(tzinfo=TZ_SP)
    else:
        target = target.astimezone(TZ_SP)
    return target.isoformat()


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
        conn = sqlite3.connect(self.db_path)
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
        """Registra uma escrita do agente na trilha de auditoria/undo."""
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
        """Retorna a última ação do agente ainda não desfeita."""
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
        """Marca um registro de undo como já aplicado."""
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
        """Define/atualiza o adiamento de um item e retorna a contagem acumulada de adiamentos."""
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
        """Retorna (until_at, snooze_count) para um item, ou None se não estiver adiado."""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT until_at, snooze_count FROM snooze_until WHERE block_id = ?",
                (block_id,),
            ).fetchone()
        if row is None:
            return None
        return _from_iso(str(row["until_at"])), int(row["snooze_count"])

    def clear_snooze(self, block_id: str) -> None:
        """Remove o adiamento ativo de um item (ex.: ao concluir ou cancelar)."""
        with self._connect() as conn:
            conn.execute("DELETE FROM snooze_until WHERE block_id = ?", (block_id,))

    # -------------------------------------------------------------------------
    # sent_alerts & last_alert (base para Fase 2 — RF-LEM-03, RF-LEM-07)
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

    def clear_alerts_for_item(self, block_id: str, now: datetime | None = None) -> None:
        """Encerra alertas/snooze pendentes quando o item é concluído ou cancelado (RF-ITM-08)."""
        ts = _to_iso(now)
        with self._connect() as conn:
            conn.execute("DELETE FROM snooze_until WHERE block_id = ?", (block_id,))
            conn.execute(
                "UPDATE last_alert SET resolved_at = ? WHERE block_id = ? AND resolved_at IS NULL",
                (ts, block_id),
            )

    def reset_schedule_alerts(self, block_id: str) -> None:
        """Limpa controle de alertas de um item quando sua data/hora é remarcada (RF-ITM-10)."""
        with self._connect() as conn:
            conn.execute("DELETE FROM sent_alerts WHERE block_id = ?", (block_id,))
            conn.execute("DELETE FROM snooze_until WHERE block_id = ?", (block_id,))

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
        """Adiciona uma mensagem ao histórico curto e mantém no máximo `max_messages`."""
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
        """Retorna as mensagens recentes em ordem cronológica."""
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
