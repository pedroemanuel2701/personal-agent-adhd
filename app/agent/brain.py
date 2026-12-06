"""Orquestrador da LLM (google-genai Interactions API) com tools e histórico curto."""

from __future__ import annotations

import asyncio
import base64
import json
import logging
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

from google import genai

from app.agent.prompts import HELP_MESSAGE, build_system_prompt, is_help_command
from app.agent.tools import AgentToolkit
from app.config import Settings, now_sp
from app.repositories.markdown_repo import MarkdownRepository
from app.repositories.state_repo import StateRepository

logger = logging.getLogger(__name__)

_MAX_TOOL_ROUNDS = 6

_MIME_BY_SUFFIX: dict[str, str] = {
    ".ogg": "audio/ogg",
    ".opus": "audio/ogg",
    ".mp3": "audio/mpeg",
    ".wav": "audio/wav",
    ".m4a": "audio/mp4",
}


class AgentBrain:
    """Conecta entrada do usuário (texto ou áudio) ao Gemini com Function Calling."""

    def __init__(
        self,
        *,
        settings: Settings,
        markdown_repo: MarkdownRepository,
        state_repo: StateRepository,
        toolkit: AgentToolkit | None = None,
        client: genai.Client | None = None,
        clock: Callable[[], datetime] = now_sp,
    ) -> None:
        self.settings = settings
        self.markdown_repo = markdown_repo
        self.state_repo = state_repo
        self._clock = clock
        self.toolkit = toolkit or AgentToolkit(markdown_repo, state_repo, clock=clock)
        self._client = client

    def _get_client(self) -> genai.Client:
        if self._client is not None:
            return self._client
        api_key = (
            self.settings.gemini_api_key.get_secret_value()
            if self.settings.gemini_api_key
            else None
        )
        self._client = genai.Client(api_key=api_key) if api_key else genai.Client()
        return self._client

    def _build_history_prefix(self) -> str:
        recent = self.state_repo.get_recent_messages(limit=12)
        if not recent:
            return ""
        lines = ["Histórico recente da conversa:"]
        for msg in recent:
            label = "Usuário" if msg["role"] == "user" else "Assistente"
            lines.append(f"- {label}: {msg['content']}")
        return "\n".join(lines) + "\n\n"

    async def _build_prompt_with_profile_alerts(self, now: datetime) -> str:
        profile_res = await self.markdown_repo.read_profile()
        alerts: list[str] = []
        for err in profile_res.errors:
            alerts.append(f"{err.file_name} (linha {err.line_number}): {err.reason}")
        for warn in profile_res.warnings:
            alerts.append(f"{warn.file_name}: {warn.message}")
        if profile_res.sync_conflicts:
            alerts.append(
                f"Conflitos de sincronização no vault: {', '.join(profile_res.sync_conflicts)}"
            )
        return build_system_prompt(now, profile_res.profile, system_alerts=alerts or None)

    async def process_text(self, user_message: str) -> str:
        """Processa uma mensagem de texto do usuário e retorna a resposta do agente."""
        now = self._clock()
        if is_help_command(user_message):
            self.state_repo.append_message("user", user_message, now=now)
            self.state_repo.append_message("assistant", HELP_MESSAGE, now=now)
            return HELP_MESSAGE

        system_instruction = await self._build_prompt_with_profile_alerts(now)
        history_prefix = self._build_history_prefix()

        prompt_input = f"{history_prefix}Mensagem atual do usuário:\n{user_message}"
        reply = await self._run_interaction_loop(
            initial_input=prompt_input,
            system_instruction=system_instruction,
        )

        self.state_repo.append_message("user", user_message, now=now)
        self.state_repo.append_message("assistant", reply, now=now)
        return reply

    async def process_audio_file(self, audio_path: Path, caption: str | None = None) -> str:
        """Envia um arquivo de áudio (ex.: .ogg Opus do WhatsApp) ao Gemini com tools ativas.

        Usado na Fase 1 para validar empiricamente áudio .ogg/Opus em pt-BR (define uso de ffmpeg na Fase 2).
        """
        if not audio_path.exists():
            raise FileNotFoundError(f"Arquivo de áudio não encontrado: {audio_path}")

        mime_type = _MIME_BY_SUFFIX.get(audio_path.suffix.lower(), "audio/ogg")
        audio_b64 = base64.b64encode(audio_path.read_bytes()).decode("ascii")

        now = self._clock()
        system_instruction = await self._build_prompt_with_profile_alerts(now)
        history_prefix = self._build_history_prefix()

        text_prompt = (
            f"{history_prefix}"
            "O usuário enviou o áudio abaixo em português do Brasil. "
            "Transcreva/resuma brevemente o que entendeu e execute as ações necessárias."
        )
        if caption:
            text_prompt += f"\nLegenda enviada junto: {caption}"

        initial_input: list[dict[str, Any]] = [
            {"type": "text", "text": text_prompt},
            {"type": "audio", "data": audio_b64, "mime_type": mime_type},
        ]

        reply = await self._run_interaction_loop(
            initial_input=initial_input,
            system_instruction=system_instruction,
        )

        self.state_repo.append_message("user", f"[Áudio: {audio_path.name}]", now=now)
        self.state_repo.append_message("assistant", reply, now=now)
        return reply

    async def _run_interaction_loop(
        self,
        *,
        initial_input: Any,
        system_instruction: str,
    ) -> str:
        client = self._get_client()
        tools = self.toolkit.get_tool_declarations()

        interaction = await asyncio.to_thread(
            client.interactions.create,
            model=self.settings.gemini_model,
            input=initial_input,
            system_instruction=system_instruction,
            tools=tools,
        )

        for _ in range(_MAX_TOOL_ROUNDS):
            steps = getattr(interaction, "steps", None) or []
            function_calls = [s for s in steps if getattr(s, "type", None) == "function_call"]
            if not function_calls:
                break

            tool_results: list[dict[str, Any]] = []
            for call in function_calls:
                call_name = call.name
                call_args = dict(call.arguments or {})
                logger.info("tool_call name=%s", call_name)
                result_dict, is_error = await self.toolkit.execute(call_name, call_args)
                tool_results.append(
                    {
                        "type": "function_result",
                        "call_id": call.id,
                        "name": call_name,
                        "result": json.dumps(result_dict, ensure_ascii=False),
                        "is_error": is_error,
                    }
                )

            interaction = await asyncio.to_thread(
                client.interactions.create,
                model=self.settings.gemini_model,
                input=tool_results,
                previous_interaction_id=interaction.id,
                system_instruction=system_instruction,
                tools=tools,
            )

        output_text = getattr(interaction, "output_text", None)
        return (output_text or "").strip() or "Não consegui gerar uma resposta agora. Pode repetir?"
