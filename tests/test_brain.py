"""Testes unitários do AgentBrain (non-blocking event loop, function calling e logs sem PII)."""

from __future__ import annotations

import asyncio
import logging
import shutil
import time as time_mod
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from app.agent.brain import AgentBrain
from app.config import TZ_SP, Settings
from app.repositories.markdown_repo import MarkdownRepository
from app.repositories.state_repo import StateRepository

REPO_ROOT = Path(__file__).resolve().parent.parent
VAULT_EXAMPLE = REPO_ROOT / "vault.example"
FIXED_NOW = datetime(2026, 12, 6, 10, 0, tzinfo=TZ_SP)


class _FakeInteractions:
    def __init__(self, responses: list[Any], delay_s: float = 0.0) -> None:
        self._responses = list(responses)
        self._delay_s = delay_s
        self.calls: list[dict[str, Any]] = []

    def create(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        if self._delay_s > 0:
            time_mod.sleep(self._delay_s)
        return self._responses.pop(0)


class _FakeClient:
    def __init__(self, responses: list[Any], delay_s: float = 0.0) -> None:
        self.interactions = _FakeInteractions(responses, delay_s=delay_s)


@pytest.mark.asyncio
async def test_brain_nao_bloqueia_event_loop_durante_chamada_llm(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    shutil.copytree(VAULT_EXAMPLE, vault)
    settings = Settings(vault_dir=vault, data_dir=tmp_path / "data")
    fake_client = _FakeClient(
        responses=[SimpleNamespace(id="int_1", steps=[], output_text="Resposta pronta.")],
        delay_s=0.15,
    )
    brain = AgentBrain(
        settings=settings,
        markdown_repo=MarkdownRepository(vault),
        state_repo=StateRepository(settings.sqlite_path),
        client=fake_client,  # type: ignore[arg-type]
        clock=lambda: FIXED_NOW,
    )

    ticks = 0

    async def _ticker() -> None:
        nonlocal ticks
        for _ in range(4):
            await asyncio.sleep(0.02)
            ticks += 1

    reply, _ = await asyncio.gather(brain.process_text("Oi"), _ticker())
    assert reply == "Resposta pronta."
    # Se o event loop tivesse bloqueado na chamada síncrona, _ticker só rodaria depois
    assert ticks == 4


@pytest.mark.asyncio
async def test_brain_function_calling_historico_e_logs_sem_pii(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    vault = tmp_path / "vault"
    shutil.copytree(VAULT_EXAMPLE, vault)
    settings = Settings(vault_dir=vault, data_dir=tmp_path / "data")
    state_repo = StateRepository(settings.sqlite_path)

    step_call = SimpleNamespace(
        type="function_call",
        id="fc_1",
        name="listar_itens",
        arguments={"situacao": "pendentes"},
    )
    fake_client = _FakeClient(
        responses=[
            SimpleNamespace(id="int_1", steps=[step_call], output_text=None),
            SimpleNamespace(id="int_2", steps=[], output_text="Você tem 4 itens pendentes."),
        ]
    )

    brain = AgentBrain(
        settings=settings,
        markdown_repo=MarkdownRepository(vault),
        state_repo=state_repo,
        client=fake_client,  # type: ignore[arg-type]
        clock=lambda: FIXED_NOW,
    )

    secret_phrase = "Boleto secreto R$ 9.876,54 CPF 123.456.789-00"
    with caplog.at_level(logging.INFO, logger="app.agent.brain"):
        reply = await brain.process_text(secret_phrase)

    assert reply == "Você tem 4 itens pendentes."
    assert len(fake_client.interactions.calls) == 2
    assert fake_client.interactions.calls[1]["previous_interaction_id"] == "int_1"

    # Logs registram apenas o nome da tool, nunca PII do usuário
    assert "tool_call name=listar_itens" in caplog.text
    assert secret_phrase not in caplog.text
    assert "9.876,54" not in caplog.text

    # Histórico curto salvo no SQLite
    recent = state_repo.get_recent_messages()
    assert len(recent) == 2
    assert recent[0]["role"] == "user"
    assert recent[1]["role"] == "assistant"
