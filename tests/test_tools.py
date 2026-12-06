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
