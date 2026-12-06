"""Testes unitários do AgentToolkit (tools.py) com relógio `now` injetado."""

from __future__ import annotations

import shutil
from datetime import datetime
from pathlib import Path

import pytest

from app.agent.tools import AgentToolkit
from app.config import TZ_SP
from app.repositories.markdown_repo import MarkdownRepository
from app.repositories.state_repo import StateRepository

REPO_ROOT = Path(__file__).resolve().parent.parent
VAULT_EXAMPLE = REPO_ROOT / "vault.example"

FIXED_NOW = datetime(2026, 12, 6, 10, 0, tzinfo=TZ_SP)


@pytest.fixture
def toolkit(tmp_path: Path) -> AgentToolkit:
    vault = tmp_path / "vault"
    shutil.copytree(VAULT_EXAMPLE, vault)
    md_repo = MarkdownRepository(vault)
    st_repo = StateRepository(tmp_path / "state.sqlite3")
    return AgentToolkit(md_repo, st_repo, clock=lambda: FIXED_NOW)


@pytest.mark.asyncio
async def test_criar_item_eco_data_e_bloqueio_passado(toolkit: AgentToolkit) -> None:
    # Data no passado deve exigir confirmação (RF-ITM-05)
    past_res = await toolkit.criar_item(
        title="Dentista antigo",
        tipo="compromisso",
        data="2026-12-05",
        hora="15:00",
    )
    assert past_res["status"] == "needs_confirmation"
    assert past_res["reason"] == "past_datetime"

    # Data futura gera eco completo com dia da semana (RF-ITM-04)
    ok_res = await toolkit.criar_item(
        title="Dentista",
        tipo="compromisso",
        data="2026-12-11",
        hora="18:00",
    )
    assert ok_res["status"] == "ok"
    assert "sexta" in ok_res["confirmacao_eco"]
    assert "11/12/2026" in ok_res["confirmacao_eco"]
    assert "18:00" in ok_res["confirmacao_eco"]


@pytest.mark.asyncio
async def test_criar_item_tardio_e_janela_de_silencio(toolkit: AgentToolkit) -> None:
    # Falta 20 min -> informa tempo restante (RF-ITM-05)
    late_res = await toolkit.criar_item(
        title="Call rápida",
        tipo="compromisso",
        data="2026-12-06",
        hora="10:20",
    )
    assert late_res["status"] == "ok"
    assert any("20 min" in n for n in late_res["notes"])

    # Horário dentro da janela de silêncio (23:00–07:30) -> avisa (RF-LEM-06)
    quiet_res = await toolkit.criar_item(
        title="Tomar remédio noturno",
        tipo="compromisso",
        data="2026-12-06",
        hora="23:30",
    )
    assert quiet_res["status"] == "ok"
    assert any("janela de silêncio" in n for n in quiet_res["notes"])


@pytest.mark.asyncio
async def test_desambiguacao_obrigatoria_ao_concluir(toolkit: AgentToolkit) -> None:
    await toolkit.criar_item(
        title="Pagar Cartão Nubank",
        tipo="boleto",
        data="2026-12-15",
    )
    await toolkit.criar_item(
        title="Pagar Cartão Inter",
        tipo="boleto",
        data="2026-12-16",
    )

    # Busca ambígua nunca escolhe sozinha (RF-ITM-08, RN-05)
    amb = await toolkit.concluir_item(busca="Pagar Cartão")
    assert amb["status"] == "ambiguous"
    assert len(amb["candidates"]) == 2

    # Concluir por block_id específico funciona e repetir retorna already_completed
    target_id = amb["candidates"][0]["block_id"]
    done1 = await toolkit.concluir_item(block_id=target_id)
    assert done1["status"] == "ok"

    done2 = await toolkit.concluir_item(block_id=target_id)
    assert done2["status"] == "already_completed"


@pytest.mark.asyncio
async def test_adiar_nao_muda_data_e_bloqueia_depois_do_horario(toolkit: AgentToolkit) -> None:
    # Item a1b2c3 é Consulta Dentista | 2026-12-10 15:00
    res_ok = await toolkit.adiar_lembrete(block_id="a1b2c3", minutos=30)
    assert res_ok["status"] == "ok"
    assert res_ok["snooze_count"] == 1

    # 3º adiamento gera nota neutra sugerindo remarcar/cancelar (RF-LEM-10)
    await toolkit.adiar_lembrete(block_id="a1b2c3", minutos=30)
    res_3 = await toolkit.adiar_lembrete(block_id="a1b2c3", minutos=30)
    assert res_3["snooze_count"] == 3
    assert any("3 vezes" in n for n in res_3["notes"])

    # Adiar para depois do horário do item sugere remarcar (RF-ITM-09)
    res_late = await toolkit.adiar_lembrete(
        block_id="a1b2c3",
        ate_horario="2026-12-11 10:00",
    )
    assert res_late["status"] == "needs_reschedule"

    # Confirma que a data original no agenda.md NÃO mudou
    listed = await toolkit.listar_itens(busca="Dentista")
    assert listed["com_hora"][0]["data"] == "2026-12-10"
    assert listed["com_hora"][0]["hora"] == "15:00"


@pytest.mark.asyncio
async def test_desfazer_ultima_acao_e_perfil_readonly(toolkit: AgentToolkit) -> None:
    created = await toolkit.criar_item(title="Item temporário", tipo="tarefa")
    assert created["status"] == "ok"

    undo_res = await toolkit.desfazer_ultima_acao()
    assert undo_res["status"] == "ok"

    listed = await toolkit.listar_itens(busca="Item temporário")
    assert listed["total"] == 0

    # perfil.md é read-only: existe ler_perfil, nenhuma tool de escrita de perfil
    tool_names = {t["name"] for t in toolkit.get_tool_declarations()}
    assert "ler_perfil" in tool_names
    assert not any("perfil" in n and n != "ler_perfil" for n in tool_names)


@pytest.mark.asyncio
async def test_homonimo_pago_e_pendente_prioriza_pendente(toolkit: AgentToolkit) -> None:
    # Já existe '- [x] Pagar Conta de Luz | 2026-12-05 18:00 | boleto | R$ 145,00 ^m4n5o6'
    novo = await toolkit.criar_item(
        title="Pagar Conta de Luz",
        tipo="boleto",
        data="2027-01-05",
        hora="18:00",
        valor="R$ 150,00",
    )
    assert novo["status"] == "ok"
    novo_id = novo["item"]["block_id"]

    # Buscar por título deve priorizar o pendente sem dar falso 'ambiguous'
    res = await toolkit.concluir_item(busca="Pagar Conta de Luz")
    assert res["status"] == "ok"
    assert res["item"]["block_id"] == novo_id


@pytest.mark.asyncio
async def test_adiar_e_cancelar_recusam_item_ja_concluido_por_block_id(
    toolkit: AgentToolkit,
) -> None:
    # m4n5o6 já está concluído no vault.example/agenda.md
    res_snooze = await toolkit.adiar_lembrete(block_id="m4n5o6", minutos=30)
    assert res_snooze["status"] == "invalid_state"

    res_cancel = await toolkit.cancelar_item(block_id="m4n5o6")
    assert res_cancel["status"] == "invalid_state"


@pytest.mark.asyncio
async def test_adiar_boleto_sem_hora_depois_do_vencimento_sugere_remarcar(
    toolkit: AgentToolkit,
) -> None:
    boleto = await toolkit.criar_item(
        title="Pagar IPVA",
        tipo="boleto",
        data="2026-12-10",
    )
    assert boleto["status"] == "ok"
    bid = boleto["item"]["block_id"]

    # Adiar para 2026-12-12 (após vencimento 2026-12-10) deve pedir remarcação (RF-ITM-09)
    res_late = await toolkit.adiar_lembrete(
        block_id=bid,
        ate_horario="2026-12-12 09:00",
    )
    assert res_late["status"] == "needs_reschedule"

    # Adiar para o mesmo dia do vencimento deve funcionar
    res_ok = await toolkit.adiar_lembrete(
        block_id=bid,
        ate_horario="2026-12-10 15:00",
    )
    assert res_ok["status"] == "ok"


@pytest.mark.asyncio
async def test_listar_itens_respeita_limite_por_secao_e_mostrar_todos(
    toolkit: AgentToolkit,
) -> None:
    for i in range(7):
        await toolkit.criar_item(title=f"Tarefa extra {i}", tipo="tarefa")

    # Padrão limite=5 (RF-ITM-07 + RF-RIT-03)
    res_limited = await toolkit.listar_itens(tipo="tarefa")
    assert len(res_limited["dia_inteiro_ou_sem_hora"]) == 5
    assert res_limited["sem_hora_restantes"] == 4  # 2 do vault.example + 7 criadas = 9; 9 - 5 = 4
    assert res_limited["total"] == 9

    res_all = await toolkit.listar_itens(tipo="tarefa", mostrar_todos=True)
    assert len(res_all["dia_inteiro_ou_sem_hora"]) == 9
    assert res_all["sem_hora_restantes"] == 0


@pytest.mark.asyncio
async def test_editar_item_renomear_preserva_sent_alerts_e_remarcar_reseta(
    toolkit: AgentToolkit,
) -> None:
    """RF-ITM-06 (aceite) + RF-ITM-10 + RF-ITM-05: renomear mantém alertas; remarcar reseta."""
    # Registra alerta enviado para Consulta Dentista (^a1b2c3 — 2026-12-10 15:00)
    toolkit.state_repo.record_sent_alert("a1b2c3", "1h_before", now=FIXED_NOW)
    assert toolkit.state_repo.has_sent_alert("a1b2c3", "1h_before") is True

    # 1. Renomear título apenas NÃO altera block_id e NÃO limpa sent_alerts (RF-ITM-06)
    res_rename = await toolkit.editar_item(
        block_id="a1b2c3",
        novo_titulo="Consulta Dentista Dr. Silva",
    )
    assert res_rename["status"] == "ok"
    assert res_rename["item"]["block_id"] == "a1b2c3"
    assert res_rename["confirmacao_eco"].startswith("Atualizado:")
    assert toolkit.state_repo.has_sent_alert("a1b2c3", "1h_before") is True

    # 2. Remarcar para o passado bloqueia sem confirmar_passado (RF-ITM-05)
    res_past = await toolkit.editar_item(
        block_id="a1b2c3",
        nova_data="2026-12-05",
        nova_hora="10:00",
    )
    assert res_past["status"] == "needs_confirmation"
    assert res_past["reason"] == "past_datetime"

    # 3. Remarcar data/hora futura reseta sent_alerts mantendo block_id (RF-ITM-10)
    res_resched = await toolkit.editar_item(
        block_id="a1b2c3",
        nova_data="2026-12-11",
        nova_hora="16:30",
    )
    assert res_resched["status"] == "ok"
    assert res_resched["item"]["block_id"] == "a1b2c3"
    assert "sexta" in res_resched["confirmacao_eco"]
    assert "11/12/2026" in res_resched["confirmacao_eco"]
    assert "16:30" in res_resched["confirmacao_eco"]
    assert toolkit.state_repo.has_sent_alert("a1b2c3", "1h_before") is False

    # 4. confirmar_passado=True permite criação explícita no passado (RF-ITM-05)
    res_past_ok = await toolkit.criar_item(
        title="Boleto retroativo",
        tipo="boleto",
        data="2026-12-04",
        confirmar_passado=True,
    )
    assert res_past_ok["status"] == "ok"
    assert res_past_ok["item"]["atrasado"] is True


@pytest.mark.asyncio
async def test_listar_itens_filtros_periodo_situacao_e_ordem_cronologica(
    toolkit: AgentToolkit,
) -> None:
    """RF-ITM-07: filtros hoje/amanha/semana/atrasados/concluidos/cancelados e ordenação."""
    # FIXED_NOW = 2026-12-06 10:00
    await toolkit.criar_item(
        title="Reunião tarde hoje",
        tipo="compromisso",
        data="2026-12-06",
        hora="16:00",
    )
    await toolkit.criar_item(
        title="Reunião manhã hoje",
        tipo="compromisso",
        data="2026-12-06",
        hora="11:00",
    )
    await toolkit.criar_item(
        title="Aniversário hoje",
        tipo="compromisso",
        data="2026-12-06",
        dia_inteiro=True,
    )
    await toolkit.criar_item(
        title="Academia amanhã",
        tipo="compromisso",
        data="2026-12-07",
        hora="08:00",
    )
    await toolkit.criar_item(
        title="Boleto atrasado",
        tipo="boleto",
        data="2026-12-04",
        confirmar_passado=True,
    )

    # Hoje: com_hora em ordem cronológica (11:00 antes de 16:00), dia-inteiro em bloco separado
    hoje = await toolkit.listar_itens(periodo="hoje")
    assert [it["title"] for it in hoje["com_hora"]] == [
        "Reunião manhã hoje",
        "Reunião tarde hoje",
    ]
    assert [it["title"] for it in hoje["dia_inteiro_ou_sem_hora"]] == ["Aniversário hoje"]

    # Amanhã
    amanha = await toolkit.listar_itens(periodo="amanha")
    assert [it["title"] for it in amanha["com_hora"]] == ["Academia amanhã"]

    # Semana (2026-12-06 a 2026-12-12): inclui Dentista (10/12) e Internet (12/12), exclui tarefa 14/12
    semana = await toolkit.listar_itens(periodo="semana", mostrar_todos=True)
    titles_sem = {it["title"] for it in semana["com_hora"] + semana["dia_inteiro_ou_sem_hora"]}
    assert "Consulta Dentista" in titles_sem
    assert "Pagar Internet" in titles_sem
    assert "Revisar currículo e portfólio" not in titles_sem

    # Atrasados
    atrasados = await toolkit.listar_itens(situacao="atrasados")
    assert [it["title"] for it in atrasados["dia_inteiro_ou_sem_hora"]] == ["Boleto atrasado"]

    # Concluídos (aceita acento)
    concluidos = await toolkit.listar_itens(situacao="concluídos")
    assert [it["title"] for it in concluidos["com_hora"]] == ["Pagar Conta de Luz"]

    # Intervalo explícito e erros de validação
    intervalo = await toolkit.listar_itens(data_inicio="2026-12-10", data_fim="2026-12-12")
    assert len(intervalo["com_hora"]) == 2
    bad_date = await toolkit.listar_itens(data_inicio="2026-99-99")
    assert bad_date["status"] == "error"
    bad_type = await toolkit.listar_itens(tipo="invalido")
    assert bad_type["status"] == "error"


@pytest.mark.asyncio
async def test_concluir_sem_match_sugere_parecidos_e_encerra_alertas_no_sqlite(
    toolkit: AgentToolkit,
) -> None:
    """RF-ITM-08: 0 matches retorna suggestions; concluir limpa snooze e resolve last_alert."""
    miss = await toolkit.concluir_item(busca="Consulta Dentsta")
    assert miss["status"] == "not_found"
    assert "Consulta Dentista" in miss["suggestions"]

    # Cria snooze + last_alert pendente para ^a1b2c3
    await toolkit.adiar_lembrete(block_id="a1b2c3", minutos=20)
    toolkit.state_repo.record_sent_alert("a1b2c3", "15m_before", now=FIXED_NOW)
    assert toolkit.state_repo.get_snooze("a1b2c3") is not None

    done = await toolkit.concluir_item(block_id="a1b2c3")
    assert done["status"] == "ok"
    assert toolkit.state_repo.get_snooze("a1b2c3") is None


@pytest.mark.asyncio
async def test_cancelar_item_grava_traco_sai_de_pendentes_e_suporta_undo(
    toolkit: AgentToolkit,
) -> None:
    """RF-ITM-11 + RF-ITM-12: cancelar grava '- [-]' sem apagar histórico, sai de pendentes e permite undo."""
    await toolkit.adiar_lembrete(block_id="d4e5f6", minutos=15)
    cancel_res = await toolkit.cancelar_item(block_id="d4e5f6")
    assert cancel_res["status"] == "ok"
    assert cancel_res["item"]["status"] == "cancelado"
    assert toolkit.state_repo.get_snooze("d4e5f6") is None

    raw_agenda = toolkit.markdown_repo.agenda_path.read_text(encoding="utf-8")
    assert "- [-] Pagar Internet" in raw_agenda

    pendentes = await toolkit.listar_itens(situacao="pendentes", busca="Internet")
    assert pendentes["total"] == 0
    cancelados = await toolkit.listar_itens(situacao="cancelados", busca="Internet")
    assert cancelados["total"] == 1

    # Undo reverte cancelamento para pendente
    undo = await toolkit.desfazer_ultima_acao()
    assert undo["status"] == "ok"
    pendentes_after = await toolkit.listar_itens(situacao="pendentes", busca="Internet")
    assert pendentes_after["total"] == 1


@pytest.mark.asyncio
async def test_adiar_lembrete_hhmm_virada_de_dia_e_validacoes(
    toolkit: AgentToolkit,
) -> None:
    """RF-ITM-09 + RF-LEM-04: HH:MM já passado hoje agenda para amanhã; entradas inválidas dão erro."""
    # FIXED_NOW = 2026-12-06 10:00; 09:00 já passou hoje -> agenda para 2026-12-07 09:00
    res_next_day = await toolkit.adiar_lembrete(block_id="a1b2c3", ate_horario="09:00")
    assert res_next_day["status"] == "ok"
    assert res_next_day["snooze_until"].startswith("2026-12-07T09:00:00")

    # Validações de erro
    assert (await toolkit.adiar_lembrete(block_id="a1b2c3", minutos=0))["status"] == "error"
    assert (await toolkit.adiar_lembrete(block_id="a1b2c3", ate_horario="99:99"))["status"] == "error"
    assert (await toolkit.adiar_lembrete(block_id="a1b2c3"))["status"] == "error"


@pytest.mark.asyncio
async def test_metas_listar_atualizar_desambiguar_e_desfazer(
    toolkit: AgentToolkit,
) -> None:
    """RF-MET-01..02 + RF-ITM-12: CRUD completo de metas com filtro, ambiguidade e undo."""
    ativas = await toolkit.listar_metas(status="ativa")
    assert len(ativas["metas"]) == 2

    concluidas = await toolkit.listar_metas(status="concluída")
    assert len(concluidas["metas"]) == 1
    assert concluidas["metas"][0]["block_id"] == "met003"

    # Criar nova meta
    created = await toolkit.atualizar_meta(
        title="Estudar FastAPI avançado",
        periodo="mensal",
        prazo="2026-12-30",
        progresso="0/5",
    )
    assert created["status"] == "ok"
    new_id = created["meta"]["block_id"]

    # Atualizar por busca
    updated = await toolkit.atualizar_meta(
        busca="FastAPI",
        progresso="2/5",
        status="ativa",
    )
    assert updated["status"] == "ok"
    assert updated["meta"]["block_id"] == new_id
    assert updated["meta"]["progresso"] == "2/5"

    # Desfazer última ação reverte progresso em metas.md
    undo = await toolkit.desfazer_ultima_acao()
    assert undo["status"] == "ok"
    metas_after = await toolkit.listar_metas()
    reverted = next(m for m in metas_after["metas"] if m["block_id"] == new_id)
    assert reverted["progresso"] == "0/5"

    # Ambiguidade ao buscar trecho presente em 2 metas ("de")
    await toolkit.atualizar_meta(title="Estudar Docker avançado")
    amb = await toolkit.atualizar_meta(busca="avançado", progresso="1/1")
    assert amb["status"] == "ambiguous"
    assert len(amb["candidates"]) == 2

    # Erros de not_found, status e prazo inválidos
    assert (await toolkit.atualizar_meta(busca="Inexistente"))["status"] == "not_found"
    assert (await toolkit.atualizar_meta(block_id="nope99"))["status"] == "not_found"
    assert (await toolkit.atualizar_meta(title="X", status="pausada"))["status"] == "error"
    assert (await toolkit.atualizar_meta(title="X", prazo="2026-02-30"))["status"] == "error"


@pytest.mark.asyncio
async def test_ler_perfil_e_dispatcher_execute_erros(toolkit: AgentToolkit) -> None:
    """RF-PER-01..02 + resiliência do dispatcher de tools."""
    prof = await toolkit.ler_perfil()
    assert prof["status"] == "ok"
    assert prof["perfil"]["timezone"] == "America/Sao_Paulo"
    assert prof["perfil"]["briefing_matinal"] == "08:30"
    assert prof["perfil"]["tom"] == "neutro"

    # Tool desconhecida
    res_unknown, is_err = await toolkit.execute("deletar_banco", {})
    assert is_err is True
    assert res_unknown["status"] == "error"

    # Argumentos inesperados (TypeError capturado sem quebrar loop)
    res_bad_args, is_err_args = await toolkit.execute("ler_perfil", {"nao_existe": 123})
    assert is_err_args is True
    assert "Argumentos inválidos" in res_bad_args["message"]


@pytest.mark.asyncio
async def test_criar_tipos_completos_dia_inteiro_boleto_valor_e_passado_sem_hora(
    toolkit: AgentToolkit,
) -> None:
    """RF-ITM-01 + RF-ITM-04 + RF-ITM-05: dia inteiro, boleto com valor e bloqueio de data passada sem hora."""
    # Compromisso de dia inteiro
    all_day = await toolkit.criar_item(
        title="Aniversário Mãe",
        tipo="compromisso",
        data="2026-12-18",
        dia_inteiro=True,
    )
    assert all_day["status"] == "ok"
    assert "(dia inteiro)" in all_day["confirmacao_eco"]
    assert all_day["item"]["dia_inteiro"] is True

    # Boleto com valor -> eco inclui valor e is_critical=True automaticamente
    boleto = await toolkit.criar_item(
        title="Pagar Condomínio",
        tipo="boleto",
        data="2026-12-20",
        valor="R$ 450,00",
    )
    assert boleto["status"] == "ok"
    assert "R$ 450,00" in boleto["confirmacao_eco"]
    assert boleto["item"]["critica"] is True

    # Data só com dia no passado (sem hora) exige confirmação na criação e na edição
    past_day = await toolkit.criar_item(
        title="Boleto ontem",
        tipo="boleto",
        data="2026-12-05",
    )
    assert past_day["status"] == "needs_confirmation"
    assert past_day["reason"] == "past_datetime"

    past_edit = await toolkit.editar_item(
        block_id=boleto["item"]["block_id"],
        nova_data="2026-12-05",
    )
    assert past_edit["status"] == "needs_confirmation"


@pytest.mark.asyncio
async def test_editar_todos_atributos_e_validacoes_de_entrada(toolkit: AgentToolkit) -> None:
    """RF-ITM-10: editar tipo, valor, crítica, local, obs, ignorar_silencio e erros de entrada."""
    # j1k2l3 é 'Organizar mesa de trabalho | tarefa'
    upd = await toolkit.editar_item(
        block_id="j1k2l3",
        novo_titulo="Pagar Taxa Mesa",
        novo_tipo="boleto",
        nova_data="2026-12-22",
        novo_valor="R$ 80,00",
        critica=True,
        ignorar_silencio=True,
        local="Banco",
        obs="boleto em PDF",
    )
    assert upd["status"] == "ok"
    assert upd["item"]["block_id"] == "j1k2l3"
    assert upd["item"]["tipo"] == "boleto"
    assert upd["item"]["valor"] == "R$ 80,00"
    assert upd["item"]["ignorar_silencio"] is True
    assert upd["item"]["local"] == "Banco"
    assert upd["item"]["obs"] == "boleto em PDF"

    # Erros de validação em editar_item e _resolve_item
    assert (await toolkit.editar_item(block_id="nope99", novo_titulo="X"))["status"] == "not_found"
    assert (await toolkit.editar_item())["status"] == "error"
    assert (await toolkit.editar_item(block_id="j1k2l3", novo_tipo="foo"))["status"] == "error"
    assert (await toolkit.editar_item(block_id="j1k2l3", nova_data="2026-02-30"))["status"] == "error"
    assert (await toolkit.editar_item(block_id="j1k2l3", nova_hora="99:99"))["status"] == "error"


@pytest.mark.asyncio
async def test_cancelamento_ambiguo_exige_confirmacao_e_nao_cancela(
    toolkit: AgentToolkit,
) -> None:
    """RF-ITM-11 + RNF-SEG-06: cancelamento ambíguo nunca escolhe sozinho nem altera o arquivo."""
    await toolkit.criar_item(title="Reunião Projeto Alpha", tipo="tarefa")
    await toolkit.criar_item(title="Reunião Projeto Beta", tipo="tarefa")

    before = toolkit.markdown_repo.agenda_path.read_text(encoding="utf-8")
    amb = await toolkit.cancelar_item(busca="Reunião Projeto")
    assert amb["status"] == "ambiguous"
    assert len(amb["candidates"]) == 2
    assert toolkit.markdown_repo.agenda_path.read_text(encoding="utf-8") == before


@pytest.mark.asyncio
async def test_concluir_ja_concluido_por_busca_listar_todos_e_erros_visiveis(
    toolkit: AgentToolkit,
) -> None:
    """RF-ITM-07 + RF-ITM-08 + RF-ITM-14: concluir já concluído por busca, situacao=todos e parse_errors."""
    # 'Pagar Conta de Luz' já está concluído no vault.example
    already = await toolkit.concluir_item(busca="Pagar Conta de Luz")
    assert already["status"] == "already_completed"

    # Cancela 1 item e adiciona 1 linha inválida manualmente no agenda.md
    await toolkit.cancelar_item(block_id="j1k2l3")
    with toolkit.markdown_repo.agenda_path.open("a", encoding="utf-8") as fh:
        fh.write("- [ ] Linha malformada sem tipo nem data\n")

    res_all = await toolkit.listar_itens(periodo="todos", situacao="todos", mostrar_todos=True)
    statuses = {
        it["status"] for it in res_all["com_hora"] + res_all["dia_inteiro_ou_sem_hora"]
    }
    assert statuses == {"pendente", "concluido", "cancelado"}
    assert len(res_all["parse_errors"]) == 1
    assert "Linha malformada" in res_all["parse_errors"][0]["raw_line"]


@pytest.mark.asyncio
async def test_janela_de_silencio_diurna_desabilitada_e_excecao(toolkit: AgentToolkit) -> None:
    """RF-LEM-06: cobre silêncio diurno (start < end), desabilitado (start == end) e ignorar_silencio."""
    # Janela diurna 13:00–15:00
    toolkit.markdown_repo.perfil_path.write_text(
        "---\nsilencio_inicio: '13:00'\nsilencio_fim: '15:00'\n---\n",
        encoding="utf-8",
    )
    in_quiet = await toolkit.criar_item(
        title="Consulta na soneca",
        tipo="compromisso",
        data="2026-12-08",
        hora="14:00",
    )
    assert any("janela de silêncio" in n for n in in_quiet["notes"])

    # Exceção explícita ignorar_silencio=True não gera aviso de silêncio
    with_exc = await toolkit.criar_item(
        title="Remédio urgente",
        tipo="compromisso",
        data="2026-12-08",
        hora="14:00",
        ignorar_silencio=True,
    )
    assert not any("janela de silêncio" in n for n in with_exc["notes"])

    # Janela desabilitada (inicio == fim)
    toolkit.markdown_repo.perfil_path.write_text(
        "---\nsilencio_inicio: '22:00'\nsilencio_fim: '22:00'\n---\n",
        encoding="utf-8",
    )
    no_quiet = await toolkit.criar_item(
        title="Evento sem silêncio",
        tipo="compromisso",
        data="2026-12-08",
        hora="22:00",
    )
    assert not any("janela de silêncio" in n for n in no_quiet["notes"])
