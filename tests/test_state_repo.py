"""Testes unitários do StateRepository (SQLite operacional)."""

from __future__ import annotations

from datetime import datetime, timedelta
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
