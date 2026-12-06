"""Testes unitários do MarkdownRepository (docs/SPEC_AGENDA.md, metas.md e perfil.md)."""

from __future__ import annotations

import shutil
from datetime import UTC, date, datetime, time
from pathlib import Path

import pytest

from app.config import TZ_SP
from app.models import AgendaItem, GoalItem, GoalStatus, ItemStatus, ItemType, UndoRecord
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


@pytest.mark.asyncio
async def test_apply_undo_whitelist_e_recusa_block_id_duplicado(tmp_path: Path) -> None:
    repo = MarkdownRepository(tmp_path)
    now = datetime(2026, 12, 6, 10, 0, tzinfo=TZ_SP)

    # Whitelist bloqueia perfil.md e qualquer path fora de {agenda.md, metas.md}
    for bad_file in ("perfil.md", "../fora.md"):
        res = await repo.apply_undo(
            UndoRecord(
                file_name=bad_file,
                block_id="a1b2c3",
                operation="update",
                previous_line="old",
                new_line="new",
                created_at=now,
            )
        )
        assert res.success is False
        assert "não é permitido" in res.message

    # Block ID duplicado no arquivo deve recusar undo
    line = "- [ ] Tarefa X | tarefa ^dup123"
    (tmp_path / "agenda.md").write_text(f"{line}\n{line}\n", encoding="utf-8")
    res_dup = await repo.apply_undo(
        UndoRecord(
            file_name="agenda.md",
            block_id="dup123",
            operation="create",
            previous_line=None,
            new_line=line,
            created_at=now,
        )
    )
    assert res_dup.success is False
    assert "duplicado" in res_dup.message


@pytest.mark.asyncio
async def test_remarcar_dia_inteiro_com_hora_remove_flag_automaticamente(tmp_path: Path) -> None:
    (tmp_path / "agenda.md").write_text(
        "- [ ] Aniversário | 2026-12-18 | compromisso | dia-inteiro ^b2c3d4\n",
        encoding="utf-8",
    )
    repo = MarkdownRepository(tmp_path)
    updated, _, new_line, _ = await repo.update_agenda_item(
        "b2c3d4",
        due_time=time(19, 30),
    )
    assert updated.dia_inteiro is False
    assert updated.due_time == time(19, 30)
    assert "dia-inteiro" not in new_line
    assert "2026-12-18 19:30" in new_line


@pytest.mark.asyncio
async def test_agenda_erros_gramatica_detalhados_sempre_visiveis(tmp_path: Path) -> None:
    """SPEC_AGENDA §2 + RF-ITM-14: toda violação de gramática gera ParseError com linha e motivo."""
    (tmp_path / "agenda.md").write_text(
        "- [ ]  | tarefa ^err001\n"
        "- [ ] Segmento vazio | | tarefa ^err002\n"
        "- [ ] Tipo duplo | tarefa | boleto | 2026-12-10 ^err003\n"
        "- [ ] Data dupla | 2026-12-10 | 2026-12-11 | boleto ^err004\n"
        "- [ ] Valor duplo | 2026-12-10 | boleto | R$ 10,00 | R$ 20,00 ^err005\n"
        "- [ ] Campo vazio | tarefa | local:   ^err006\n"
        "- [ ] Segmento estranho | tarefa | foo-bar ^err007\n"
        "- [ ] Compromisso sem data | compromisso ^err008\n"
        "- [ ] Compromisso conflito | 2026-12-10 15:00 | compromisso | dia-inteiro ^err009\n"
        "- [ ] Item válido preservado | tarefa ^ok0001\n",
        encoding="utf-8",
    )
    repo = MarkdownRepository(tmp_path)
    res = await repo.read_agenda()

    assert [it.block_id for it in res.items] == ["ok0001"]
    assert len(res.errors) == 9
    assert [e.line_number for e in res.errors] == list(range(1, 10))
    reasons = " | ".join(e.reason for e in res.errors)
    assert "Título do item ausente" in reasons
    assert "Segmento vazio" in reasons
    assert "Tipo duplicado" in reasons
    assert "Data/hora duplicada" in reasons
    assert "Valor monetário duplicado" in reasons
    assert "Valor vazio" in reasons
    assert "Segmento não reconhecido" in reasons
    assert "Compromisso exige data" in reasons
    assert "horário marcado e tag 'dia-inteiro'" in reasons


@pytest.mark.asyncio
async def test_metas_parser_erros_visiveis_auto_id_e_undo(tmp_path: Path) -> None:
    """RF-ITM-14 + RF-MET-01..02 + RF-ITM-12: metas.md reporta erros, gera IDs e suporta undo."""
    (tmp_path / "metas.md").write_text(
        "# Metas\n\n"
        "- [ ] Meta sem ID | periodo: semanal | prazo: 2026-12-20 | status: ativa\n"
        "- [ ] Meta prazo inválido | prazo: 2026-02-30 ^merr01\n"
        "- [ ] Meta status inválido | status: pausada ^merr02\n"
        "- [ ] Meta segmento desconhecido | aleatorio ^merr03\n"
        "- [ ] Meta ID ruim | status: ativa ^BAD_ID\n"
        "- [ ] Meta dup 1 | status: ativa ^mdup01\n"
        "- [ ] Meta dup 2 | status: ativa ^mdup01\n",
        encoding="utf-8",
    )
    repo = MarkdownRepository(tmp_path)
    res = await repo.read_goals(auto_assign_ids=True)

    assert len(res.goals) == 2
    assert len(res.assigned_ids) == 1
    assert len(res.errors) == 5
    reasons = " | ".join(e.reason for e in res.errors)
    assert "Data de prazo inválida" in reasons
    assert "Status de meta inválido" in reasons
    assert "Segmento não reconhecido" in reasons
    assert "Block ID inválido" in reasons
    assert "Block ID duplicado" in reasons

    # Upsert (create) + undo remove linha criada em metas.md
    now = datetime(2026, 12, 6, 10, 0, tzinfo=TZ_SP)
    goal, prev_line, new_line, _ = await repo.upsert_goal(
        title="Ler 2 livros",
        periodo="mensal",
        prazo=date(2026, 12, 31),
        progresso="0/2",
        principal=True,
    )
    assert prev_line is None
    assert goal.principal is True

    undo_create = await repo.apply_undo(
        UndoRecord(
            file_name="metas.md",
            block_id=goal.block_id,
            operation="create",
            previous_line=None,
            new_line=new_line,
            created_at=now,
        )
    )
    assert undo_create.success is True
    assert goal.block_id not in repo.metas_path.read_text(encoding="utf-8")

    # Upsert (update) + undo na meta com ID único auto-atribuído restaura linha anterior intacta
    unique_id = res.assigned_ids[0]
    upd_goal, prev_upd, new_upd, _ = await repo.upsert_goal(
        block_id=unique_id,
        status=GoalStatus.CONCLUIDA,
        progresso="100%",
    )
    assert upd_goal.status == GoalStatus.CONCLUIDA
    undo_upd = await repo.apply_undo(
        UndoRecord(
            file_name="metas.md",
            block_id=unique_id,
            operation="update",
            previous_line=prev_upd,
            new_line=new_upd,
            created_at=now,
        )
    )
    assert undo_upd.success is True
    assert prev_upd is not None and prev_upd in repo.metas_path.read_text(encoding="utf-8")


@pytest.mark.asyncio
async def test_apply_undo_item_removido_arquivo_ausente_e_registro_inconsistente(
    tmp_path: Path,
) -> None:
    """RF-ITM-12: apply_undo nunca corrompe arquivo quando item sumiu ou registro é inválido."""
    repo = MarkdownRepository(tmp_path)
    now = datetime(2026, 12, 6, 10, 0, tzinfo=TZ_SP)

    # Arquivo inexistente
    res_no_file = await repo.apply_undo(
        UndoRecord(
            file_name="agenda.md",
            block_id="a1b2c3",
            operation="create",
            previous_line=None,
            new_line="- [ ] X | tarefa ^a1b2c3",
            created_at=now,
        )
    )
    assert res_no_file.success is False
    assert "não encontrado" in res_no_file.message

    # Item removido manualmente pelo usuário
    (tmp_path / "agenda.md").write_text("# Agenda\n", encoding="utf-8")
    res_removed = await repo.apply_undo(
        UndoRecord(
            file_name="agenda.md",
            block_id="a1b2c3",
            operation="update",
            previous_line="- [ ] Old | tarefa ^a1b2c3",
            new_line="- [ ] New | tarefa ^a1b2c3",
            created_at=now,
        )
    )
    assert res_removed.success is False
    assert "não existe mais" in res_removed.message

    # Registro inconsistente (update sem previous_line)
    line = "- [ ] New | tarefa ^a1b2c3"
    (tmp_path / "agenda.md").write_text(f"{line}\n", encoding="utf-8")
    res_inconsistent = await repo.apply_undo(
        UndoRecord(
            file_name="agenda.md",
            block_id="a1b2c3",
            operation="update",
            previous_line=None,
            new_line=line,
            created_at=now,
        )
    )
    assert res_inconsistent.success is False
    assert "inconsistente" in res_inconsistent.message


@pytest.mark.asyncio
async def test_perfil_yaml_quebrado_nao_fechado_nao_dict_e_timezone_invalido(
    tmp_path: Path,
) -> None:
    """RF-PER-01..03: perfil.md corrompido cai nos padrões e sempre reporta erro/aviso."""
    repo = MarkdownRepository(tmp_path)

    # 1. YAML não fechado com '---'
    (tmp_path / "perfil.md").write_text("---\nacordar: '07:00'\n", encoding="utf-8")
    res_unclosed = await repo.read_profile()
    assert res_unclosed.profile.acordar == time(7, 30)  # fallback
    assert any("não fechado" in e.reason for e in res_unclosed.errors)

    # 2. YAML com erro de sintaxe
    (tmp_path / "perfil.md").write_text("---\nacordar: [invalido\n---\n", encoding="utf-8")
    res_syntax = await repo.read_profile()
    assert res_syntax.profile.briefing_matinal == time(8, 30)
    assert any("YAML inválido" in e.reason for e in res_syntax.errors)

    # 3. YAML não-mapeamento (lista)
    (tmp_path / "perfil.md").write_text("---\n- item1\n- item2\n---\n", encoding="utf-8")
    res_list = await repo.read_profile()
    assert res_list.profile.tom == "neutro"
    assert any("mapeamento" in e.reason for e in res_list.errors)

    # 4. Timezone inválido + tom vazio
    (tmp_path / "perfil.md").write_text(
        "---\ntimezone: Mars/Olympus\ntom: '   '\n---\n",
        encoding="utf-8",
    )
    res_tz = await repo.read_profile()
    assert res_tz.profile.timezone == "America/Sao_Paulo"
    assert res_tz.profile.tom == "neutro"
    assert any("timezone" in w.message for w in res_tz.warnings)


def test_models_is_overdue_respeita_status_horario_e_timezone() -> None:
    """RF-ITM-01 + RF-MET-02 + RN-08: 'atrasado' é derivado e respeita America/Sao_Paulo."""
    # 2026-12-06 10:00 America/Sao_Paulo == 2026-12-06 13:00 UTC
    now_utc = datetime(2026, 12, 6, 13, 0, tzinfo=UTC)

    past_item = AgendaItem(
        block_id="a1b2c3",
        title="Consulta passada",
        item_type=ItemType.COMPROMISSO,
        due_date=date(2026, 12, 6),
        due_time=time(9, 59),
    )
    future_item = AgendaItem(
        block_id="b2c3d4",
        title="Consulta futura",
        item_type=ItemType.COMPROMISSO,
        due_date=date(2026, 12, 6),
        due_time=time(10, 1),
    )
    done_past = past_item.model_copy(update={"status": ItemStatus.CONCLUIDO})
    canceled_past = past_item.model_copy(update={"status": ItemStatus.CANCELADO})
    boleto_today = AgendaItem(
        block_id="c3d4e5",
        title="Boleto hoje",
        item_type=ItemType.BOLETO,
        due_date=date(2026, 12, 6),
    )
    boleto_yesterday = AgendaItem(
        block_id="d4e5f6",
        title="Boleto ontem",
        item_type=ItemType.BOLETO,
        due_date=date(2026, 12, 5),
    )

    assert past_item.is_overdue(now_utc) is True
    assert future_item.is_overdue(now_utc) is False
    assert done_past.is_overdue(now_utc) is False
    assert canceled_past.is_overdue(now_utc) is False
    assert boleto_today.is_overdue(now_utc) is False
    assert boleto_yesterday.is_overdue(now_utc) is True

    goal_late = GoalItem(block_id="g00001", title="Meta", prazo=date(2026, 12, 5))
    goal_done = goal_late.model_copy(update={"status": GoalStatus.CONCLUIDA})
    assert goal_late.is_overdue(now_utc) is True
    assert goal_done.is_overdue(now_utc) is False


@pytest.mark.asyncio
async def test_serializacao_completa_agenda_meta_abandonada_e_vault_novo(tmp_path: Path) -> None:
    """RF-ITM-01 + RF-MET-02 + SPEC_AGENDA: serialização completa de extras e criação em vault vazio."""
    new_vault = tmp_path / "vault_inexistente"
    repo = MarkdownRepository(new_vault)
    assert repo.detect_sync_conflicts() == []
    assert (await repo.read_agenda()).items == []

    # Cria agenda.md e metas.md do zero com todos os campos opcionais
    item, line, _ = await repo.create_agenda_item(
        title="Tomar remédio",
        item_type=ItemType.TAREFA,
        due_date=date(2026, 12, 10),
        due_time=time(8, 0),
        critica=True,
        ignorar_silencio=True,
        local="Casa",
        obs="tomar com água",
        recorrencia="diaria",
    )
    assert "critica" in line
    assert "ignorar-silencio" in line
    assert "local: Casa" in line
    assert "obs: tomar com água" in line
    assert "recorrencia: diaria" in line

    # clear_due_time e clear_due_date em update_agenda_item
    upd1, _, _, _ = await repo.update_agenda_item(item.block_id, clear_due_time=True)
    assert upd1.due_time is None and upd1.due_date == date(2026, 12, 10)
    upd2, _, _, _ = await repo.update_agenda_item(item.block_id, clear_due_date=True)
    assert upd2.due_date is None and upd2.due_time is None

    # block_id inexistente levanta KeyError
    with pytest.raises(KeyError):
        await repo.update_agenda_item("zzz999", title="Não existe")

    # Meta abandonada serializa com '- [-]'
    goal, _, goal_line, _ = await repo.upsert_goal(
        title="Meta pausada",
        status=GoalStatus.ABANDONADA,
    )
    assert goal.status == GoalStatus.ABANDONADA
    assert goal_line.startswith("- [-]")


@pytest.mark.asyncio
async def test_edicao_manual_externa_preservada_ao_atualizar_outro_item(tmp_vault: Path) -> None:
    """RF-ITM-13 + RNF-DAD-02: edição manual em item B entre leitura e escrita de A nunca é sobrescrita."""
    repo = MarkdownRepository(tmp_vault)

    # Agente lê agenda inicialmente
    initial = await repo.read_agenda()
    assert any(it.block_id == "a1b2c3" for it in initial.items)

    # Usuário edita manualmente outro item (^d4e5f6) e adiciona um item novo no Obsidian
    raw = repo.agenda_path.read_text(encoding="utf-8")
    raw = raw.replace("R$ 119,90", "R$ 129,90")
    raw += "- [ ] Item criado no Obsidian | tarefa\n"
    repo.agenda_path.write_text(raw, encoding="utf-8")

    # Agente atualiza apenas ^a1b2c3 — releitura sob lock preserva todas as edições manuais
    await repo.update_agenda_item("a1b2c3", local="Clínica Nova")

    final = await repo.read_agenda()
    assert final.errors == []
    internet = next(it for it in final.items if it.block_id == "d4e5f6")
    dentista = next(it for it in final.items if it.block_id == "a1b2c3")
    assert internet.amount == "R$ 129,90"
    assert dentista.local == "Clínica Nova"
    assert any(it.title == "Item criado no Obsidian" for it in final.items)
