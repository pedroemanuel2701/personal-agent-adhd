"""Orquestrador da LLM (google-genai Interactions API) com tools, atalhos e resiliência."""

from __future__ import annotations

import asyncio
import base64
import json
import logging
from collections.abc import Awaitable, Callable
from datetime import datetime
from pathlib import Path
from typing import Any

from google import genai

from app.agent.prompts import HELP_MESSAGE, build_system_prompt, is_help_command
from app.agent.shortcuts import ShortcutHandler
from app.agent.tools import AgentToolkit
from app.config import Settings, now_sp
from app.repositories.markdown_repo import MarkdownRepository
from app.repositories.state_repo import StateRepository

logger = logging.getLogger(__name__)

_MAX_TOOL_ROUNDS = 6
_MAX_AUDIO_DURATION_SECONDS = 120
_RETRY_BACKOFF_SECONDS: tuple[float, ...] = (1.5, 4.0)

LLM_UNAVAILABLE_MESSAGE = "Não consegui processar agora, tente em alguns minutos."
LLM_QUOTA_REACHED_MESSAGE = (
    "Atingi o limite diário de chamadas de IA por hoje. "
    "Seus lembretes automáticos e respostas curtas (*ok*, *feito*, *30*) continuam funcionando normalmente."
)
AUDIO_TOO_LONG_MESSAGE = (
    "Esse áudio passou de 2 minutos. Pode mandar um áudio mais curto ou enviar por texto?"
)

_MIME_BY_SUFFIX: dict[str, str] = {
    ".ogg": "audio/ogg",
    ".opus": "audio/ogg",
    ".mp3": "audio/mpeg",
    ".wav": "audio/wav",
    ".m4a": "audio/mp4",
}


class AgentBrain:
    """Conecta entrada do usuário (texto ou áudio) a atalhos determinísticos e ao Gemini."""

    def __init__(
        self,
        *,
        settings: Settings,
        markdown_repo: MarkdownRepository,
        state_repo: StateRepository,
        toolkit: AgentToolkit | None = None,
        client: genai.Client | None = None,
        clock: Callable[[], datetime] = now_sp,
        sleep_fn: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self.settings = settings
        self.markdown_repo = markdown_repo
        self.state_repo = state_repo
        self._clock = clock
        self._sleep = sleep_fn
        self.toolkit = toolkit or AgentToolkit(markdown_repo, state_repo, clock=clock)
        self.shortcuts = ShortcutHandler(
            markdown_repo=markdown_repo,
            state_repo=state_repo,
            toolkit=self.toolkit,
            clock=clock,
        )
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

    def _check_and_consume_llm_quota(self, now: datetime) -> bool:
        """Verifica teto diário de IA (RNF-SEG-07, RNF-CUS-01). Retorna False se esgotado."""
        limit = self.settings.max_llm_calls_per_day
        current = self.state_repo.get_llm_calls_today(now=now)
        if current >= limit:
            logger.warning(
                "llm_quota_exhausted",
                extra={"status": "skipped", "reason": "daily_limit_reached"},
            )
            return False

        new_count = self.state_repo.increment_llm_calls(now=now)
        warn_threshold = max(1, int(limit * 0.8))
        today_str = now.date().isoformat()
        if new_count >= warn_threshold and self.state_repo.get_meta("llm_quota_warned_date") != today_str:
            self.state_repo.set_meta("llm_quota_warned_date", today_str, now=now)
            logger.warning(
                "llm_quota_80_percent",
                extra={"status": "warning", "reason": f"{new_count}/{limit}"},
            )
        return True

    async def process_text(self, user_message: str) -> str:
        """Processa mensagem de texto: ajuda -> atalhos determinísticos -> LLM."""
        now = self._clock()
        if is_help_command(user_message):
            self.state_repo.append_message("user", user_message, now=now)
            self.state_repo.append_message("assistant", HELP_MESSAGE, now=now)
            return HELP_MESSAGE

        shortcut_reply = await self.shortcuts.try_handle(user_message)
        if shortcut_reply is not None:
            logger.info("shortcut_handled", extra={"status": "handled"})
            self.state_repo.append_message("user", user_message, now=now)
            self.state_repo.append_message("assistant", shortcut_reply, now=now)
            return shortcut_reply

        if not self._check_and_consume_llm_quota(now):
            return LLM_QUOTA_REACHED_MESSAGE

        system_instruction = await self._build_prompt_with_profile_alerts(now)
        history_prefix = self._build_history_prefix()
        prompt_input = f"{history_prefix}Mensagem atual do usuário:\n{user_message}"

        try:
            reply = await self._run_interaction_loop(
                initial_input=prompt_input,
                system_instruction=system_instruction,
            )
        except Exception as exc:
            logger.error(
                "llm_processing_failed",
                extra={"status": "failed", "reason": type(exc).__name__},
            )
            return LLM_UNAVAILABLE_MESSAGE

        self.state_repo.append_message("user", user_message, now=now)
        self.state_repo.append_message("assistant", reply, now=now)
        return reply

    async def process_audio_bytes(
        self,
        audio_bytes: bytes,
        *,
        mime_type: str = "audio/ogg",
        caption: str | None = None,
        duration_seconds: int | None = None,
        label: str = "nota_de_voz.ogg",
    ) -> str:
        """Processa áudio em memória (.ogg/Opus nativo, sem deixar arquivo em disco — RNF-PRI-04)."""
        if duration_seconds is not None and duration_seconds > _MAX_AUDIO_DURATION_SECONDS:
            return AUDIO_TOO_LONG_MESSAGE

        now = self._clock()
        if not self._check_and_consume_llm_quota(now):
            return LLM_QUOTA_REACHED_MESSAGE

        audio_b64 = base64.b64encode(audio_bytes).decode("ascii")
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

        try:
            reply = await self._run_interaction_loop(
                initial_input=initial_input,
                system_instruction=system_instruction,
            )
        except Exception as exc:
            logger.error(
                "llm_audio_processing_failed",
                extra={"status": "failed", "reason": type(exc).__name__},
            )
            return LLM_UNAVAILABLE_MESSAGE

        self.state_repo.append_message("user", f"[Áudio: {label}]", now=now)
        self.state_repo.append_message("assistant", reply, now=now)
        return reply

    async def process_audio_file(self, audio_path: Path, caption: str | None = None) -> str:
        """Envia um arquivo de áudio local (ex.: CLI) ao Gemini com tools ativas."""
        if not audio_path.exists():
            raise FileNotFoundError(f"Arquivo de áudio não encontrado: {audio_path}")

        mime_type = _MIME_BY_SUFFIX.get(audio_path.suffix.lower(), "audio/ogg")
        return await self.process_audio_bytes(
            audio_path.read_bytes(),
            mime_type=mime_type,
            caption=caption,
            label=audio_path.name,
        )

    async def polish_ritual_text(self, deterministic_text: str, *, ritual_type: str) -> str:
        """Opcionalmente reescreve o ritual com IA, com fallback automático ao determinístico (RNF-DIS-06)."""
        if not self.settings.use_llm_for_rituals:
            return deterministic_text

        now = self._clock()
        if not self._check_and_consume_llm_quota(now):
            return deterministic_text

        profile_res = await self.markdown_repo.read_profile()
        prompt = (
            "Reescreva o ritual abaixo de forma ainda mais natural, breve e acolhedora em pt-BR, "
            "mantendo TODOS os itens, horários, valores, meta principal e avisos do sistema intactos, "
            "usando apenas negrito simples (*texto*) e listas com '-', sem tabelas nem títulos '#', "
            "e com no máximo 1150 caracteres.\n\n"
            f"Ritual ({ritual_type}):\n{deterministic_text}"
        )
        try:
            interaction = await self._call_interactions_with_retry(
                model=self.settings.gemini_model,
                input=prompt,
                system_instruction=(
                    f"Você é o Pharos. Tom: {profile_res.profile.tom}. "
                    "Nunca omita avisos de erro, conflitos ou boletos."
                ),
            )
            polished = (getattr(interaction, "output_text", None) or "").strip()
            if polished and len(polished) <= 1200:
                return polished
        except Exception as exc:
            logger.warning(
                "ritual_llm_fallback",
                extra={"ritual_type": ritual_type, "status": "fallback", "reason": type(exc).__name__},
            )
        return deterministic_text

    async def _call_interactions_with_retry(self, **kwargs: Any) -> Any:
        client = self._get_client()
        max_attempts = 1 + max(0, int(self.settings.llm_max_retries))
        last_exc: Exception | None = None

        for attempt in range(max_attempts):
            try:
                return await asyncio.wait_for(
                    asyncio.to_thread(client.interactions.create, **kwargs),
                    timeout=self.settings.llm_timeout_seconds,
                )
            except Exception as exc:
                last_exc = exc
                if attempt + 1 >= max_attempts:
                    break
                delay = _RETRY_BACKOFF_SECONDS[min(attempt, len(_RETRY_BACKOFF_SECONDS) - 1)]
                logger.warning(
                    "llm_retry",
                    extra={"attempt": attempt + 1, "reason": type(exc).__name__},
                )
                await self._sleep(delay)

        assert last_exc is not None
        raise last_exc

    async def _run_interaction_loop(
        self,
        *,
        initial_input: Any,
        system_instruction: str,
    ) -> str:
        tools = self.toolkit.get_tool_declarations()

        interaction = await self._call_interactions_with_retry(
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

            interaction = await self._call_interactions_with_retry(
                model=self.settings.gemini_model,
                input=tool_results,
                previous_interaction_id=interaction.id,
                system_instruction=system_instruction,
                tools=tools,
            )

        output_text = getattr(interaction, "output_text", None)
        return (output_text or "").strip() or "Não consegui gerar uma resposta agora. Pode repetir?"
