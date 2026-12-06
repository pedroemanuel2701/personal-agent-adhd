"""Testes unitários do AgentBrain (non-blocking event loop, function calling e logs sem PII)."""

from __future__ import annotations

import asyncio
import base64
import logging
import shutil
import time as time_mod
from datetime import UTC, datetime, time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from app.agent.brain import _MAX_TOOL_ROUNDS, AgentBrain
from app.agent.prompts import build_system_prompt
from app.config import TZ_SP, Settings
from app.models import UserProfile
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


@pytest.mark.asyncio
async def test_brain_expoe_avisos_de_perfil_e_conflitos_no_system_prompt(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    shutil.copytree(VAULT_EXAMPLE, vault)
    # Corrompe um campo de perfil.md e adiciona arquivo de conflito de sync
    (vault / "perfil.md").write_text("---\nbriefing_matinal: '99:99'\n---\n", encoding="utf-8")
    (vault / "agenda.sync-conflict-20261206.md").write_text("# conflito\n", encoding="utf-8")

    settings = Settings(vault_dir=vault, data_dir=tmp_path / "data")
    fake_client = _FakeClient(
        responses=[SimpleNamespace(id="int_1", steps=[], output_text="Ok, anotado.")]
    )
    brain = AgentBrain(
        settings=settings,
        markdown_repo=MarkdownRepository(vault),
        state_repo=StateRepository(settings.sqlite_path),
        client=fake_client,  # type: ignore[arg-type]
        clock=lambda: FIXED_NOW,
    )

    await brain.process_text("Oi")
    sys_prompt = fake_client.interactions.calls[0]["system_instruction"]
    assert "Avisos do Sistema" in sys_prompt
    assert "briefing_matinal" in sys_prompt
    assert "agenda.sync-conflict-20261206.md" in sys_prompt


def test_build_system_prompt_injeta_timezone_regras_tdah_e_avisos() -> None:
    """RF-CON-01 + RF-CON-04 + RN-08: prompt converte UTC para SP, inclui regras TDAH e avisos."""
    # 2026-12-06 13:45 UTC == 2026-12-06 10:45 America/Sao_Paulo (domingo)
    now_utc = datetime(2026, 12, 6, 13, 45, tzinfo=UTC)
    profile = UserProfile(
        tom="direto",
        silencio_inicio=time(22, 30),
        silencio_fim=time(7, 0),
        raw_notes="Prefiro listas curtas.",
    )

    prompt_clean = build_system_prompt(now_utc, profile)
    assert "2026-12-06 (domingo)" in prompt_clean
    assert "10:45" in prompt_clean
    assert "America/Sao_Paulo" in prompt_clean
    assert "direto" in prompt_clean
    assert "22:30 até 07:00" in prompt_clean
    assert "Prefiro listas curtas." in prompt_clean
    assert "português do Brasil" in prompt_clean
    assert "uma pergunta por vez" in prompt_clean
    assert "perfil.md` é somente leitura" in prompt_clean
    assert "## Avisos do Sistema" not in prompt_clean

    prompt_with_alerts = build_system_prompt(
        now_utc,
        profile,
        system_alerts=["agenda.md linha 4 inválida"],
    )
    assert "## Avisos do Sistema" in prompt_with_alerts
    assert "agenda.md linha 4 inválida" in prompt_with_alerts


@pytest.mark.asyncio
async def test_brain_fallback_output_vazio_e_injecao_de_historico(tmp_path: Path) -> None:
    """RF-CON-03 + resiliência: output_text vazio retorna fallback amigável e histórico é injetado."""
    vault = tmp_path / "vault"
    shutil.copytree(VAULT_EXAMPLE, vault)
    settings = Settings(vault_dir=vault, data_dir=tmp_path / "data")
    state_repo = StateRepository(settings.sqlite_path)

    fake_client = _FakeClient(
        responses=[
            SimpleNamespace(id="int_1", steps=[], output_text="   "),
            SimpleNamespace(id="int_2", steps=[], output_text="Confirmado."),
        ]
    )
    brain = AgentBrain(
        settings=settings,
        markdown_repo=MarkdownRepository(vault),
        state_repo=state_repo,
        client=fake_client,  # type: ignore[arg-type]
        clock=lambda: FIXED_NOW,
    )

    reply1 = await brain.process_text("Oi")
    assert reply1 == "Não consegui gerar uma resposta agora. Pode repetir?"

    # Segunda mensagem deve receber o histórico recente do primeiro turno (RF-CON-03)
    reply2 = await brain.process_text("E amanhã?")
    assert reply2 == "Confirmado."
    second_input = fake_client.interactions.calls[1]["input"]
    assert "Histórico recente da conversa:" in second_input
    assert "- Usuário: Oi" in second_input


@pytest.mark.asyncio
async def test_brain_respeita_limite_maximo_de_rodadas_de_tools(tmp_path: Path) -> None:
    """RNF confiabilidade: loop de Function Calling nunca entra em loop infinito."""
    vault = tmp_path / "vault"
    shutil.copytree(VAULT_EXAMPLE, vault)
    settings = Settings(vault_dir=vault, data_dir=tmp_path / "data")

    infinite_call = SimpleNamespace(
        type="function_call",
        id="fc_loop",
        name="ler_perfil",
        arguments={},
    )
    # 1 chamada inicial + _MAX_TOOL_ROUNDS rodadas = _MAX_TOOL_ROUNDS + 1 respostas
    responses = [
        SimpleNamespace(id=f"int_{i}", steps=[infinite_call], output_text=None)
        for i in range(_MAX_TOOL_ROUNDS + 1)
    ]
    fake_client = _FakeClient(responses=responses)
    brain = AgentBrain(
        settings=settings,
        markdown_repo=MarkdownRepository(vault),
        state_repo=StateRepository(settings.sqlite_path),
        client=fake_client,  # type: ignore[arg-type]
        clock=lambda: FIXED_NOW,
    )

    reply = await brain.process_text("Verifique meu perfil")
    assert len(fake_client.interactions.calls) == _MAX_TOOL_ROUNDS + 1
    assert reply == "Não consegui gerar uma resposta agora. Pode repetir?"


@pytest.mark.asyncio
async def test_brain_process_audio_file_payload_mime_historico_e_erros(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """RF-CON-02 + RN-07: áudio .ogg envia base64/MIME correto, não grava binário no histórico nem PII nos logs."""
    vault = tmp_path / "vault"
    shutil.copytree(VAULT_EXAMPLE, vault)
    settings = Settings(vault_dir=vault, data_dir=tmp_path / "data")
    state_repo = StateRepository(settings.sqlite_path)

    audio_bytes = b"OggS-fake-opus-payload-12345"
    audio_file = tmp_path / "mensagem.ogg"
    audio_file.write_bytes(audio_bytes)

    fake_client = _FakeClient(
        responses=[SimpleNamespace(id="int_a1", steps=[], output_text="Entendi seu áudio.")]
    )
    brain = AgentBrain(
        settings=settings,
        markdown_repo=MarkdownRepository(vault),
        state_repo=state_repo,
        client=fake_client,  # type: ignore[arg-type]
        clock=lambda: FIXED_NOW,
    )

    with caplog.at_level(logging.DEBUG, logger="app"):
        reply = await brain.process_audio_file(audio_file, caption="Boleto R$ 543,21")

    assert reply == "Entendi seu áudio."
    sent_input = fake_client.interactions.calls[0]["input"]
    assert isinstance(sent_input, list)
    assert sent_input[0]["type"] == "text"
    assert "Boleto R$ 543,21" in sent_input[0]["text"]
    assert sent_input[1] == {
        "type": "audio",
        "data": base64.b64encode(audio_bytes).decode("ascii"),
        "mime_type": "audio/ogg",
    }

    # Histórico registra apenas referência curta do áudio (sem base64)
    recent = state_repo.get_recent_messages()
    assert recent[0]["content"] == "[Áudio: mensagem.ogg]"
    assert "543,21" not in caplog.text

    # Arquivo inexistente levanta FileNotFoundError
    with pytest.raises(FileNotFoundError):
        await brain.process_audio_file(tmp_path / "nao_existe.ogg")


@pytest.mark.asyncio
async def test_brain_criacao_multiplos_itens_na_mesma_mensagem_e_erro_yaml_perfil(
    tmp_path: Path,
) -> None:
    """RF-ITM-02 + RF-PER-03: 1 mensagem cria vários itens em paralelo e YAML quebrado vai nos Avisos."""
    vault = tmp_path / "vault"
    shutil.copytree(VAULT_EXAMPLE, vault)
    (vault / "perfil.md").write_text("---\nacordar: [quebrado\n---\n", encoding="utf-8")

    settings = Settings(_env_file=None, vault_dir=vault, data_dir=tmp_path / "data")  # type: ignore[call-arg]
    call_1 = SimpleNamespace(
        type="function_call",
        id="fc_m1",
        name="criar_item",
        arguments={"title": "Pagar Água", "tipo": "boleto", "data": "2026-12-18"},
    )
    call_2 = SimpleNamespace(
        type="function_call",
        id="fc_m2",
        name="criar_item",
        arguments={"title": "Comprar remédio", "tipo": "tarefa"},
    )
    fake_client = _FakeClient(
        responses=[
            SimpleNamespace(id="int_m1", steps=[call_1, call_2], output_text=None),
            SimpleNamespace(id="int_m2", steps=[], output_text="Os dois itens foram anotados."),
        ]
    )
    md_repo = MarkdownRepository(vault)
    brain = AgentBrain(
        settings=settings,
        markdown_repo=md_repo,
        state_repo=StateRepository(settings.sqlite_path),
        client=fake_client,  # type: ignore[arg-type]
        clock=lambda: FIXED_NOW,
    )

    reply = await brain.process_text("Anota boleto de água dia 18 e tarefa comprar remédio")
    assert reply == "Os dois itens foram anotados."

    # Erro de YAML em perfil.md foi injetado nos Avisos do Sistema do prompt
    sys_prompt = fake_client.interactions.calls[0]["system_instruction"]
    assert "## Avisos do Sistema" in sys_prompt
    assert "YAML inválido" in sys_prompt

    # Ambos os itens foram gravados no agenda.md
    res = await md_repo.read_agenda()
    titles = {it.title for it in res.items}
    assert "Pagar Água" in titles
    assert "Comprar remédio" in titles


@pytest.mark.asyncio
async def test_brain_comando_ajuda_deterministico_e_vocabulario_consistente(
    tmp_path: Path,
) -> None:
    """RNF-USA-04 + RNF-USA-01/02: comando 'ajuda' responde em 1 mensagem sem chamar a LLM."""
    from app.agent.prompts import HELP_MESSAGE, is_help_command

    vault = tmp_path / "vault"
    shutil.copytree(VAULT_EXAMPLE, vault)
    settings = Settings(_env_file=None, vault_dir=vault, data_dir=tmp_path / "data")  # type: ignore[call-arg]
    fake_client = _FakeClient(responses=[])
    state_repo = StateRepository(settings.sqlite_path)
    brain = AgentBrain(
        settings=settings,
        markdown_repo=MarkdownRepository(vault),
        state_repo=state_repo,
        client=fake_client,  # type: ignore[arg-type]
        clock=lambda: FIXED_NOW,
    )

    for trigger in ("ajuda", "/ajuda", "AJUDA!", "ajuda?", "help?", "help", "?"):
        assert is_help_command(trigger) is True
    assert is_help_command("me ajuda a pagar o boleto?") is False

    reply = await brain.process_text("ajuda?")
    assert reply == HELP_MESSAGE
    assert len(fake_client.interactions.calls) == 0  # custo zero de IA
    assert len(reply) <= 1200
    assert "| :---" not in reply  # sem tabelas Markdown (RNF-USA-02)
    assert "##" not in reply  # sem cabeçalhos Markdown (RNF-USA-02)
    assert "/sair" not in reply  # HELP_MESSAGE global é agnóstico de canal (RNF-CAN-06)

    lower = reply.lower()
    for word in ("feito", "adiar", "remarcar", "cancelar", "desfazer"):
        assert word in lower

    recent = state_repo.get_recent_messages()
    assert len(recent) == 2
    assert recent[1]["content"] == HELP_MESSAGE
