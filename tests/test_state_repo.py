"""Testes unitários do StateRepository (SQLite operacional)."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path

from app.config import TZ_SP
from app.repositories.state_repo import StateRepository


def test_undo_log_lifecycle(tmp_path: Path) -> None:
    repo = StateRepository(tmp_path / "state.sqlite3")
    now = datetime(2026, 12, 6, 10, 0, tzinfo=TZ_SP)

    assert repo.get_latest_undo() is None

    rec1 = repo.record_undo(
        file_name="agenda.md",
        block_id="a1b2c3",
        operation="create",
        previous_line=None,
        new_line="- [ ] Teste | tarefa ^a1b2c3",
        now=now,
    )
    latest = repo.get_latest_undo()
    assert latest is not None
    assert latest.id == rec1.id
    assert latest.block_id == "a1b2c3"

    assert rec1.id is not None
    repo.mark_undo_applied(rec1.id, now=now + timedelta(minutes=1))
    assert repo.get_latest_undo() is None


def test_snooze_counter_and_clear(tmp_path: Path) -> None:
    repo = StateRepository(tmp_path / "state.sqlite3")
    now = datetime(2026, 12, 6, 14, 0, tzinfo=TZ_SP)

    c1 = repo.set_snooze("d4e5f6", now + timedelta(minutes=30), now=now)
    c2 = repo.set_snooze("d4e5f6", now + timedelta(minutes=60), now=now)
    c3 = repo.set_snooze("d4e5f6", now + timedelta(minutes=90), now=now)
    assert (c1, c2, c3) == (1, 2, 3)

    snooze = repo.get_snooze("d4e5f6")
    assert snooze is not None
    assert snooze[1] == 3

    repo.clear_snooze("d4e5f6")
    assert repo.get_snooze("d4e5f6") is None


def test_sent_alerts_and_reset(tmp_path: Path) -> None:
    repo = StateRepository(tmp_path / "state.sqlite3")
    now = datetime(2026, 12, 6, 14, 0, tzinfo=TZ_SP)

    assert repo.has_sent_alert("a1b2c3", "1h_before") is False
    repo.record_sent_alert("a1b2c3", "1h_before", now=now)
    # Idempotente em caso de repetição
    repo.record_sent_alert("a1b2c3", "1h_before", now=now)
    assert repo.has_sent_alert("a1b2c3", "1h_before") is True

    repo.reset_schedule_alerts("a1b2c3")
    assert repo.has_sent_alert("a1b2c3", "1h_before") is False


def test_conversation_history_window(tmp_path: Path) -> None:
    repo = StateRepository(tmp_path / "state.sqlite3")
    base = datetime(2026, 12, 6, 10, 0, tzinfo=TZ_SP)

    for i in range(20):
        repo.append_message(
            "user" if i % 2 == 0 else "assistant",
            f"msg-{i}",
            max_messages=10,
            now=base + timedelta(minutes=i),
        )

    recent = repo.get_recent_messages(limit=15)
    assert len(recent) == 10
    assert recent[0]["content"] == "msg-10"
    assert recent[-1]["content"] == "msg-19"


def test_clear_alerts_for_item_isola_por_block_id_e_resolve_last_alert(tmp_path: Path) -> None:
    """RF-ITM-08 + RF-ITM-11: encerrar item limpa snooze e resolve last_alert só daquele block_id."""
    db_path = tmp_path / "state.sqlite3"
    repo = StateRepository(db_path)
    now = datetime(2026, 12, 6, 14, 0, tzinfo=TZ_SP)

    repo.set_snooze("item01", now + timedelta(minutes=30), now=now)
    repo.set_snooze("item02", now + timedelta(minutes=30), now=now)
    repo.record_sent_alert("item01", "1h_before", now=now + timedelta(minutes=1))
    repo.record_sent_alert("item02", "1h_before", now=now + timedelta(minutes=1))

    repo.clear_alerts_for_item("item01", now=now + timedelta(minutes=5))

    assert repo.get_snooze("item01") is None
    assert repo.get_snooze("item02") is not None

    with closing(sqlite3.connect(db_path)) as conn:
        rows = dict(
            conn.execute("SELECT block_id, resolved_at FROM last_alert").fetchall()
        )
    assert rows["item01"] is not None
    assert rows["item02"] is None


def test_persistencia_entre_reinicios_e_pilha_undo_lifo(tmp_path: Path) -> None:
    """RF-LEM-07 + RF-INT-05: reinício não perde alertas enviados e undo_log segue ordem LIFO."""
    db_path = tmp_path / "state.sqlite3"
    now = datetime(2026, 12, 6, 10, 0, tzinfo=TZ_SP)

    repo1 = StateRepository(db_path)
    repo1.record_sent_alert("a1b2c3", "vespera", now=now)
    rec1 = repo1.record_undo(
        file_name="agenda.md",
        block_id="a1b2c3",
        operation="create",
        previous_line=None,
        new_line="- [ ] A | tarefa ^a1b2c3",
        now=now,
    )
    rec2 = repo1.record_undo(
        file_name="agenda.md",
        block_id="d4e5f6",
        operation="update",
        previous_line="- [ ] B1 | tarefa ^d4e5f6",
        new_line="- [ ] B2 | tarefa ^d4e5f6",
        now=now + timedelta(minutes=1),
    )
    repo1.append_message("user", "Oi", now=now)

    # Simula reinício do processo abrindo nova instância sobre o mesmo SQLite
    repo2 = StateRepository(db_path)
    assert repo2.has_sent_alert("a1b2c3", "vespera") is True

    latest = repo2.get_latest_undo()
    assert latest is not None and latest.id == rec2.id
    assert rec2.id is not None
    repo2.mark_undo_applied(rec2.id, now=now + timedelta(minutes=2))

    previous = repo2.get_latest_undo()
    assert previous is not None and previous.id == rec1.id

    repo2.clear_history()
    assert repo2.get_recent_messages() == []
    assert repo2.has_sent_alert("a1b2c3", "vespera") is True


def test_normalizacao_timezone_utc_e_naive_para_sao_paulo(tmp_path: Path) -> None:
    """RN-08: timestamps UTC e naive são normalizados para America/Sao_Paulo no SQLite."""
    repo = StateRepository(tmp_path / "state.sqlite3")

    # 13:00 UTC == 10:00 America/Sao_Paulo (-03:00)
    utc_dt = datetime(2026, 12, 6, 13, 0, tzinfo=UTC)
    repo.set_snooze("tz0001", utc_dt, now=utc_dt)
    snooze = repo.get_snooze("tz0001")
    assert snooze is not None
    assert snooze[0].tzinfo == TZ_SP
    assert snooze[0].hour == 10

    # Naive datetime assume America/Sao_Paulo
    naive_dt = datetime(2026, 12, 6, 18, 30)
    rec = repo.record_undo(
        file_name="agenda.md",
        block_id="tz0002",
        operation="create",
        previous_line=None,
        new_line="- [ ] T | tarefa ^tz0002",
        now=naive_dt,
    )
    assert rec.created_at.tzinfo == TZ_SP
    assert rec.created_at.hour == 18
