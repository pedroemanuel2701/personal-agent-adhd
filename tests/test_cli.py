"""Testes unitários do CLI local (app/cli.py — RNF-IMP-03 e RNF-CAN-06 Fase 1)."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from app import cli
from app.config import Settings
from app.repositories.markdown_repo import MarkdownRepository

REPO_ROOT = Path(__file__).resolve().parent.parent
VAULT_EXAMPLE = REPO_ROOT / "vault.example"


@pytest.mark.asyncio
async def test_print_agenda_diagnostics_exibe_itens_erros_avisos_e_conflitos(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """RF-ITM-14 + RF-INT-01: CLI exibe auto-IDs, erros de parser, avisos e conflitos de sync."""
    (tmp_path / "agenda.md").write_text(
        "- [ ] Item sem ID | tarefa\n"
        "- [ ] Remédio | 2026-12-10 08:00 | tarefa | recorrencia: diaria ^rec001\n"
        "- [ ] Linha quebrada sem tipo ^bad001\n",
        encoding="utf-8",
    )
    (tmp_path / "agenda.sync-conflict-20261206.md").write_text("# conflito\n", encoding="utf-8")

    repo = MarkdownRepository(tmp_path)
    await cli._print_agenda_diagnostics(repo)

    out = capsys.readouterr().out
    assert "Agenda (2 itens)" in out
    assert "IDs atribuídos automaticamente" in out
    assert "[ERROS DE PARSER" in out
    assert "Linha 3:" in out
    assert "[AVISOS]:" in out
    assert "recorrencia" in out
    assert "[CONFLITOS DE SYNC DETECTADOS]:" in out
    assert "agenda.sync-conflict-20261206.md" in out


@pytest.mark.asyncio
async def test_run_cli_comandos_locais_sem_credenciais_e_invocacao_fina(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """RNF-IMP-03 + RNF-CAN-06 (Fase 1): CLI roda sem credenciais e expõe comandos locais finos."""
    vault = tmp_path / "vault"
    shutil.copytree(VAULT_EXAMPLE, vault)
    test_settings = Settings(
        _env_file=None,  # type: ignore[call-arg]
        vault_dir=vault,
        data_dir=tmp_path / "data",
        gemini_api_key=None,
    )
    monkeypatch.setattr(cli, "get_settings", lambda: test_settings)

    commands = iter(
        [
            "",
            "ajuda",
            "/ajuda",
            "/agenda",
            "/perfil",
            "/undo",
            f"/audio {tmp_path / 'nao_existe.ogg'}",
            "Oi sem chave",
            "/sair",
        ]
    )
    monkeypatch.setattr("builtins.input", lambda _prompt="": next(commands))

    await cli._run_cli()
    out = capsys.readouterr().out

    assert "Pharos — CLI Local (Fase 1)" in out
    assert "Pharos — o que eu faço por você:" in out
    assert "No CLI local, você também pode usar /agenda" in out
    assert "Perfil (read-only):" in out
    assert "Não há nenhuma ação recente do agente para desfazer." in out
    assert "[ERRO áudio]:" in out
    assert "GEMINI_API_KEY não configurada" in out
    assert "Até mais!" in out
