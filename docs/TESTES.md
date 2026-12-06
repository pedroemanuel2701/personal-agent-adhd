# Pharos — Estratégia e Registro de Testes

Guia enxuto e vivo de verificação por fase, pensado tanto para humanos quanto para novas sessões de agentes de IA.

> **Regra de manutenção:** Não liste aqui cada função `test_*` individualmente (`pytest -v` é a fonte de verdade). Registre aqui apenas **comandos**, **convenções**, **cobertura por requisito (`RF-*`)**, **lacunas conhecidas** e **resultados de testes empíricos** que o `pytest` não cobre.

---

## 1. Comandos Rápidos

```powershell
# Suíte completa de testes unitários (determinísticos, sem chamadas externas)
.\.venv\Scripts\pytest.exe -v

# Linter / qualidade estática
.\.venv\Scripts\ruff.exe check app tests

# CLI local interativa (requer .env com GEMINI_API_KEY e vault/ local)
.\.venv\Scripts\python.exe -m app.cli
```

---

## 2. Convenções Obrigatórias para Novos Testes

1. **Zero chamadas externas nos unitários:** Mocar `genai.Client` (padrão `_FakeClient` em `tests/test_brain.py`), canais HTTP e relógio.
2. **Isolamento de disco:** Usar sempre `tmp_path` copiando `vault.example/` — **nunca** ler/escrever em `vault/` ou `data/` reais.
3. **Relógio determinístico:** Injetar `clock=lambda: datetime(..., tzinfo=TZ_SP)` (`America/Sao_Paulo`) em `AgentToolkit`, `AgentBrain` e (Fase 2) `rules.py`.
4. **Privacidade em logs:** Em testes de fluxo com mensagens/valores, validar com `caplog` que corpo de mensagem, valores de boletos e tokens **nunca** aparecem nos logs.
5. **Async safety:** Testes de `AgentBrain` devem garantir que chamadas síncronas de SDK rodam em thread (`asyncio.to_thread`) sem travar o event loop.

---

## 3. Mapa de Suítes (`tests/`)

| Arquivo | O que cobre |
| :--- | :--- |
| `tests/test_markdown_repo.py` | Parser estrito (`agenda.md`, `metas.md`, `perfil.md`), `^block_id` automático/duplicado, erros visíveis, conflitos `*.sync-conflict*`, escrita atômica, `apply_undo` validado e bloqueio de `\|` e `\n`. |
| `tests/test_state_repo.py` | SQLite (`WAL`): ciclo de vida de `undo_log`, contador/limpeza de `snooze_until`, idempotência/reset de `sent_alerts` e janela cronológica de `conversation_history`. |
| `tests/test_tools.py` | `AgentToolkit`: eco de data (`RF-ITM-04`), bloqueio de passado e criação tardia (`RF-ITM-05`), aviso de janela de silêncio (`RF-LEM-06`), desambiguação e prioridade de pendentes (`RF-ITM-08`), `adiar_lembrete` com/sem hora (`RF-ITM-09`), `invalid_state` em itens concluídos, `desfazer_ultima_acao` e `perfil.md` read-only. |
| `tests/test_brain.py` | `AgentBrain`: não-bloqueio do event loop, loop de *Function Calling* multi-turno, persistência de `conversation_history` e ausência de PII nos logs (`caplog`). |

---

## 4. Rastreabilidade Requisito → Cobertura (Fase 1)

| Requisito | Status | Cobertura Atual | Lacuna Conhecida (se houver) |
| :--- | :---: | :--- | :--- |
| `RF-ITM-01..03` | Parcial | `test_markdown_repo.py`, `test_tools.py` | — |
| `RF-ITM-04` (eco de data) | Coberto | `test_tools.py` + empírico CLI | — |
| `RF-ITM-05` (passado / tardia) | Coberto | `test_tools.py` | — |
| `RF-ITM-06` (ID estável) | Coberto | `test_markdown_repo.py` | Adicionar teste de aceite: renomear título **não** limpa `sent_alerts` |
| `RF-ITM-07` (consulta) | Parcial | `test_tools.py` + empírico CLI | Testar filtros (`hoje`, `semana`, `atrasados`, `cancelados`) — teto `N=5` já coberto |
| `RF-ITM-08` (concluir / ambiguidade) | Coberto | `test_tools.py` | Testar `suggestions` quando 0 matches |
| `RF-ITM-09` (adiar × remarcar) | Coberto | `test_tools.py` | — |
| `RF-ITM-10` (editar item) | Parcial | `test_markdown_repo.py` | Testar `editar_item` resetando `sent_alerts` ao mudar data/hora |
| `RF-ITM-11` (cancelar item) | Parcial | `test_tools.py` | Testar `cancelar_item` gravando `- [-]` e saindo de pendentes |
| `RF-ITM-12` / `RF-INT-05` (undo) | Coberto | `test_markdown_repo.py`, `test_state_repo.py`, `test_tools.py` + empírico CLI | Testar `apply_undo` em item removido à mão (whitelist e ID duplicado já cobertos) |
| `RF-ITM-13..14` (edição manual / erros visíveis) | Coberto | `test_markdown_repo.py` | Testar concorrência (`asyncio.gather`) sob `asyncio.Lock` |
| `RF-PER-01..03` (perfil read-only) | Coberto | `test_markdown_repo.py`, `test_tools.py` | Testar YAML quebrado/não fechado e timezone inválido |
| `RF-CON-01, 03, 04` (tom / histórico) | Coberto | `test_brain.py`, `test_state_repo.py` | Testar `build_system_prompt` (`prompts.py`) e fallback de `output_text` vazio |
| `metas.md` (base Fase 2) | Parcial | `test_markdown_repo.py` | Adicionar testes de `listar_metas` e `atualizar_meta` em `test_tools.py` |

---

## 5. Registro de Testes Empíricos por Fase

### Fase 1 — Core Local (CLI) — **Validada em 2026-12-06**

- **Ambiente:** Windows, Python `3.13.15` (`.venv`), `google-genai 3.7.0`, modelo **`gemini-4-hydrogen`** (Interactions API).
- **Unitários + Lint:** `25 passed`, `ruff check app tests` sem erros.

| Teste Empírico | Entrada | Resultado & Decisão Gerada |
| :--- | :--- | :--- |
| **Texto + Function Calling** | `"O que eu tenho na minha agenda?"` | `POST /v1/interactions` (`200 OK`) → `listar_itens` → resposta pt-BR cronológica separando itens com/sem hora e omitindo concluído. |
| **Áudio `.ogg` (Opus) pt-BR** | Áudio `.ogg` (`libopus`, 16kHz, mono, 24kbps — padrão WhatsApp): *"O que eu tenho na minha agenda essa semana?"* | `200 OK` nativo + `listar_itens(periodo="semana")` + resumo do entendimento (`RF-CON-02`). **Decisão fechada:** Fase 2 **não** precisará de `ffmpeg` no Docker. |
| **Escrita + `/undo` no CLI** | `"Anota consulta oftalmologista na sexta-feira dia 11 de dezembro as 14h"` → `/agenda` → `/undo` → `/agenda` | Eco exato (`RF-ITM-04`), escrita atômica com `^block_id` (5 → 6 itens) e reversão limpa via `/undo` (6 → 5 itens). |

### Fase 0 — Validação de Canal *(Pendente)*
- [ ] Teste de 7 dias com 1 mensagem proativa/dia na Evolution API (versão Docker fixada) para decidir canal primário (WhatsApp vs. Telegram).

### Fase 2 — Proatividade + Canal em Docker *(Pendente)*
- [ ] Testes determinísticos de `rules.py` com relógio injetado: escadas por tipo, teto de 2 tentativas, janela de silêncio, catch-up consolidado (simulação de 2h de queda com 10 alertas → 1 mensagem) e ordem `enviar → registrar` (falha de envio não consome alerta).
- [ ] Testes de atalhos curtos (`"ok"`, `"feito"`, `"30"`) via `last_alert` e validade de 2h.
- [ ] Testes de segurança do webhook (`WEBHOOK_SECRET` + whitelist `RF-ACE-01`).

### Fase 3 — Polimento e Produção 24/7 *(Pendente)*
- [ ] Testes de recorrência (`rrule`, dia 31 em meses menores, exceção em ocorrência única) e heartbeat externo.
