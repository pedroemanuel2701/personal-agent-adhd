"""CLI local para testar o Core da Fase 1 (texto, agenda, perfil, undo e áudio .ogg)."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

from app.agent.brain import AgentBrain
from app.agent.prompts import HELP_MESSAGE, is_help_command
from app.agent.tools import AgentToolkit
from app.config import get_settings
from app.repositories.markdown_repo import MarkdownRepository
from app.repositories.state_repo import StateRepository


async def _print_agenda_diagnostics(repo: MarkdownRepository) -> None:
    res = await repo.read_agenda(auto_assign_ids=True)
    print(f"\n--- Agenda ({len(res.items)} itens) ---")
    for it in res.items:
        print(f"  {it.to_markdown_line()}")
    if res.assigned_ids:
        print(f"[INFO] IDs atribuídos automaticamente: {', '.join('^' + i for i in res.assigned_ids)}")
    if res.errors:
        print("\n[ERROS DE PARSER — nunca ignorados]:")
        for err in res.errors:
            print(f"  Linha {err.line_number}: {err.reason} | {err.raw_line}")
    if res.warnings:
        print("\n[AVISOS]:")
        for warn in res.warnings:
            print(f"  {warn.message}")
    if res.sync_conflicts:
        print("\n[CONFLITOS DE SYNC DETECTADOS]:")
        for c in res.sync_conflicts:
            print(f"  - {c}")
    print()


async def _run_cli() -> None:
    settings = get_settings()
    markdown_repo = MarkdownRepository(settings.vault_dir)
    state_repo = StateRepository(settings.sqlite_path)
    toolkit = AgentToolkit(markdown_repo, state_repo)
    brain = AgentBrain(
        settings=settings,
        markdown_repo=markdown_repo,
        state_repo=state_repo,
        toolkit=toolkit,
    )

    print("Pharos — CLI Local (Fase 1)")
    print(f"Vault: {settings.vault_dir.resolve()} | SQLite: {settings.sqlite_path.resolve()}")
    print("Comandos: /agenda, /perfil, /undo, /audio <arquivo.ogg>, /ajuda, /sair\n")

    await _print_agenda_diagnostics(markdown_repo)

    while True:
        try:
            user_input = input("Você > ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\nAté mais!")
            break

        if not user_input:
            continue
        if user_input.lower() in {"/sair", "/exit", "/quit"}:
            print("Até mais!")
            break
        if is_help_command(user_input):
            cli_footer = (
                "\nNo CLI local, você também pode usar /agenda, /perfil, /undo, "
                "/audio <arquivo.ogg>, /ajuda e /sair."
            )
            print(f"\nAgente > {HELP_MESSAGE}{cli_footer}\n")
            continue
        if user_input.lower() == "/agenda":
            await _print_agenda_diagnostics(markdown_repo)
            continue
        if user_input.lower() == "/perfil":
            prof = await toolkit.ler_perfil()
            print(f"\nPerfil (read-only): {prof['perfil']}")
            if prof["parse_warnings"]:
                print(f"Avisos: {prof['parse_warnings']}")
            print()
            continue
        if user_input.lower() == "/undo":
            res = await toolkit.desfazer_ultima_acao()
            print(f"\nAgente > {res['message']}\n")
            continue
        if user_input.lower().startswith("/audio "):
            audio_file = Path(user_input[7:].strip().strip('"'))
            try:
                reply = await brain.process_audio_file(audio_file)
                print(f"\nAgente > {reply}\n")
            except Exception as exc:
                print(f"\n[ERRO áudio]: {exc}\n")
            continue

        if not settings.gemini_api_key:
            print(
                "\n[AVISO] GEMINI_API_KEY não configurada no .env. "
                "Use /agenda, /perfil, /undo ou configure a chave para conversar com a LLM.\n"
            )
            continue

        try:
            reply = await brain.process_text(user_input)
            print(f"\nAgente > {reply}\n")
        except Exception as exc:
            print(f"\n[ERRO]: {exc}\n")


def main() -> None:
    try:
        asyncio.run(_run_cli())
    except KeyboardInterrupt:
        sys.exit(0)


if __name__ == "__main__":
    main()
