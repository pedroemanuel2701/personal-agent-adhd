"""Testes unitários do MarkdownRepository (docs/SPEC_AGENDA.md, metas.md e perfil.md)."""

from __future__ import annotations

import shutil
from datetime import date, datetime, time
from pathlib import Path

import pytest

from app.config import TZ_SP
from app.models import GoalStatus, ItemStatus, ItemType, UndoRecord
from app.repositories.markdown_repo import MarkdownRepository

REPO_ROOT = Path(__file__).resolve().parent.parent
VAULT_EXAMPLE = REPO_ROOT / "vault.example"


@pytest.fixture
def tmp_vault(tmp_path: Path) -> Path:
    vault = tmp_path / "vault"
    shutil.copytree(VAULT_EXAMPLE, vault)
    return vault


@pytest.mark.asyncio
async def test_parse_vault_example_sem_erros(tmp_vault: Path) -> None:
    repo = MarkdownRepository(tmp_vault)
    agenda_res = await repo.read_agenda()
    goals_res = await repo.read_goals()
    profile_res = await repo.read_profile()

    assert agenda_res.errors == []
    assert len(agenda_res.items) == 5
    assert agenda_res.items[0].block_id == "a1b2c3"
    assert agenda_res.items[0].item_type == ItemType.COMPROMISSO
    assert agenda_res.items[1].amount == "R$ 119,90"
    assert agenda_res.items[1].is_critical is True
    assert agenda_res.items[2].critica is True
    assert agenda_res.items[4].status == ItemStatus.CONCLUIDO

    assert goals_res.errors == []
    assert len(goals_res.goals) == 3
    assert goals_res.goals[0].principal is True
    assert goals_res.goals[1].progresso == "1/3"
    assert goals_res.goals[2].status == GoalStatus.CONCLUIDA

    assert profile_res.errors == []
    assert profile_res.warnings == []
    assert profile_res.profile.briefing_matinal == time(8, 30)
    assert profile_res.profile.checkin_noturno == time(21, 0)
    assert profile_res.profile.silencio_inicio == time(23, 0)
    assert profile_res.profile.silencio_fim == time(7, 30)


@pytest.mark.asyncio
async def test_ordem_flexivel_extras_e_auto_assign_id(tmp_path: Path) -> None:
    agenda_file = tmp_path / "agenda.md"
    agenda_file.write_text(
        "# Minha Agenda\n\n"
        "> Nota do usuário preservada\n"
        "<!-- comentário HTML -->\n"
        "Texto solto sem checkbox\n\n"
        "- [ ] Consulta | compromisso | local: Clínica Centro | 2026-12-10 15:00 | obs: levar exames\n"
        "- [ ] Aniversário Mãe | 2026-12-18 | compromisso | dia-inteiro | ignorar-silencio ^b2c3d4\n"
        "- [-] Evento Cancelado | 2026-12-09 19:00 | compromisso ^p7q8r9\n"
        "- [ ] Remédio | 2026-12-10 08:00 | tarefa | recorrencia: diaria ^r1r2r3\n",
        encoding="utf-8",
    )

    repo = MarkdownRepository(tmp_path)
    res = await repo.read_agenda(auto_assign_ids=True)

    assert res.errors == []
    assert len(res.items) == 4
    assert len(res.assigned_ids) == 1
    assert len(res.warnings) == 1  # aviso de recorrência futura

    first = res.items[0]
    assert first.block_id == res.assigned_ids[0]
    assert first.local == "Clínica Centro"
    assert first.obs == "levar exames"
    assert first.due_date == date(2026, 12, 10)
    assert first.due_time == time(15, 0)

    # Verifica que o arquivo preservou cabeçalhos/comentários e gravou o ^block_id gerado
    persisted = agenda_file.read_text(encoding="utf-8")
    assert "> Nota do usuário preservada" in persisted
    assert "<!-- comentário HTML -->" in persisted
    assert f"^{first.block_id}" in persisted


@pytest.mark.asyncio
async def test_linhas_invalidas_e_id_duplicado_nunca_sao_ignorados(tmp_path: Path) -> None:
    agenda_file = tmp_path / "agenda.md"
    agenda_file.write_text(
        "- [ ] Dentista sexta às 15h ^a1b2c3\n"
        "- [ ] Pagar Aluguel | boleto ^b2c3d4\n"
        "- [ ] Reunião | 2026-12-10 | compromisso\n"
        "- [ ] Consulta | 2026-02-30 10:00 | compromisso ^c3d4e5\n"
        "- [ ] Horário ruim | 2026-12-10 25:99 | compromisso ^d4e5f6\n"
        "- [ ] ID maiúsculo | tarefa ^ABC123\n"
        "- [ ] Tarefa válida 1 | tarefa ^dup001\n"
        "- [ ] Tarefa duplicada | tarefa ^dup001\n",
        encoding="utf-8",
    )

    repo = MarkdownRepository(tmp_path)
    res = await repo.read_agenda()

    assert len(res.items) == 1
    assert res.items[0].block_id == "dup001"
    assert len(res.errors) == 7
    reasons = " | ".join(e.reason for e in res.errors)
    assert "Tipo ausente" in reasons
    assert "Boleto exige data" in reasons
    assert "dia-inteiro" in reasons
    assert "Data inexistente" in reasons
    assert "Horário inválido" in reasons
    assert "Block ID inválido" in reasons
    assert "Block ID duplicado" in reasons


@pytest.mark.asyncio
async def test_deteccao_de_conflitos_de_sync(tmp_vault: Path) -> None:
    conflict_file = tmp_vault / "agenda.sync-conflict-20261206-090000-ABCD.md"
    conflict_file.write_text("# conflito\n", encoding="utf-8")

    repo = MarkdownRepository(tmp_vault)
    res = await repo.read_agenda()

    assert res.sync_conflicts == ["agenda.sync-conflict-20261206-090000-ABCD.md"]
    # Nunca apaga nem altera a cópia conflitante (RF-INT-01)
    assert conflict_file.exists()


@pytest.mark.asyncio
async def test_create_update_e_undo_validado(tmp_vault: Path) -> None:
    repo = MarkdownRepository(tmp_vault)

    created, new_line, _ = await repo.create_agenda_item(
        title="Pagar Condomínio",
        item_type=ItemType.BOLETO,
        due_date=date(2026, 12, 20),
        due_time=time(18, 0),
        amount="R$ 450,00",
    )
    assert created.block_id
    assert "^" + created.block_id in new_line

    # Undo de criação quando linha está intacta -> remove linha
    rec_create = UndoRecord(
        file_name="agenda.md",
        block_id=created.block_id,
        operation="create",
        previous_line=None,
        new_line=new_line,
        created_at=datetime(2026, 12, 6, 10, 0, tzinfo=TZ_SP),
    )
    undo_ok = await repo.apply_undo(rec_create)
    assert undo_ok.success is True
    assert created.block_id not in repo.agenda_path.read_text(encoding="utf-8")

    # Update + edição manual posterior -> undo deve recusar (RF-ITM-12)
    updated, prev_line, upd_line, _ = await repo.update_agenda_item(
        "a1b2c3",
        title="Consulta Dentista (Confirmada)",
    )
    assert updated.block_id == "a1b2c3"  # block_id imutável

    # Simula edição manual do usuário no Obsidian
    content = repo.agenda_path.read_text(encoding="utf-8")
    edited_content = content.replace(
        "Consulta Dentista (Confirmada)",
        "Consulta Dentista (Editado na mão)",
    )
    repo.agenda_path.write_text(edited_content, encoding="utf-8")

    rec_upd = UndoRecord(
        file_name="agenda.md",
        block_id="a1b2c3",
        operation="update",
        previous_line=prev_line,
        new_line=upd_line,
        created_at=datetime(2026, 12, 6, 10, 5, tzinfo=TZ_SP),
    )
    undo_refused = await repo.apply_undo(rec_upd)
    assert undo_refused.success is False
    assert "alterado manualmente" in undo_refused.message
    assert "Editado na mão" in repo.agenda_path.read_text(encoding="utf-8")


@pytest.mark.asyncio
async def test_perfil_ausente_ou_invalido_usa_padroes_com_aviso(tmp_path: Path) -> None:
    repo = MarkdownRepository(tmp_path)

    # Perfil ausente (RF-PER-03)
    res_missing = await repo.read_profile()
    assert res_missing.profile.briefing_matinal == time(8, 30)
    assert len(res_missing.warnings) == 1

    # Campo inválido e silêncio herdando dormir/acordar (RF-PER-01 & RF-PER-03)
    (tmp_path / "perfil.md").write_text(
        "---\n"
        "acordar: '08:00'\n"
        "dormir: '22:30'\n"
        "briefing_matinal: '99:99'\n"
        "---\n\nNotas pessoais.\n",
        encoding="utf-8",
    )
    res_invalid = await repo.read_profile()
    assert res_invalid.profile.silencio_inicio == time(22, 30)
    assert res_invalid.profile.silencio_fim == time(8, 0)
    assert res_invalid.profile.briefing_matinal == time(8, 30)  # fallback padrão
    assert any("briefing_matinal" in w.message for w in res_invalid.warnings)


@pytest.mark.asyncio
async def test_bloqueia_pipe_e_quebra_de_linha_em_agenda_e_metas(tmp_vault: Path) -> None:
    repo = MarkdownRepository(tmp_vault)

    with pytest.raises(ValueError, match=r"\|"):
        await repo.create_agenda_item(
            title="Revisar A | B",
            item_type=ItemType.TAREFA,
        )

    with pytest.raises(ValueError, match="quebras de linha"):
        await repo.create_agenda_item(
            title="Tarefa normal",
            item_type=ItemType.TAREFA,
            obs="linha 1\n- [ ] item injetado | tarefa",
        )

    with pytest.raises(ValueError, match=r"\|"):
        await repo.upsert_goal(title="Meta A | B")

    with pytest.raises(ValueError, match="quebras de linha"):
        await repo.upsert_goal(title="Meta válida", progresso="1/3\nquebra")
