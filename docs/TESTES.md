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

# Avaliação crítica contra a Gemini API real (22 casos pt-BR — RNF-IA-03 / RNF-USA-03)
.\.venv\Scripts\python.exe -m tests.eval_llm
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
| `tests/test_markdown_repo.py` | Parser estrito (`agenda.md`, `metas.md`, `perfil.md`), gramática completa, `^block_id` automático/duplicado, erros visíveis, conflitos `*.sync-conflict*`, escrita atômica, `apply_undo` validado (incluindo `metas.md`, item removido, arquivo ausente e registro inconsistente), YAML quebrado/não fechado/timezone inválido, `is_overdue` e bloqueio de `\|` e `\n`. |
| `tests/test_state_repo.py` | SQLite (`WAL`): ciclo de vida e pilha LIFO de `undo_log`, contador/limpeza de `snooze_until`, idempotência/reset/isolamento de `sent_alerts` e `last_alert`, persistência após reinício, normalização de timezone (`America/Sao_Paulo`) e janela cronológica de `conversation_history`. |
| `tests/test_tools.py` | `AgentToolkit`: eco de data (`RF-ITM-04`), bloqueio/confirmação de passado e criação tardia (`RF-ITM-05`), renomear preservando `sent_alerts` (`RF-ITM-06`), filtros completos e teto `N=5` em `listar_itens` (`RF-ITM-07`/`RF-RIT-03`), desambiguação/sugestões/limpeza de alertas ao concluir (`RF-ITM-08`), `adiar_lembrete` com/sem hora e virada de dia (`RF-ITM-09`), `editar_item` resetando alertas ao remarcar (`RF-ITM-10`), `cancelar_item` com `- [-]` e undo (`RF-ITM-11`), CRUD e undo de `metas.md` (`RF-MET-01..02`), `perfil.md` read-only e erros do dispatcher `execute`. |
| `tests/test_brain.py` | `AgentBrain` e `prompts.py`: não-bloqueio do event loop, loop de *Function Calling* multi-turno com limite `_MAX_TOOL_ROUNDS`, injeção de histórico (`RF-CON-03`), fallback de `output_text` vazio, `build_system_prompt` com conversão UTC→SP e regras TDAH, `process_audio_file` (base64, MIME `.ogg`, legenda, histórico sem binário) e ausência de PII nos logs (`caplog`). |
| `tests/test_cli.py` | CLI local (`app/cli.py` — `RNF-IMP-03`, `RNF-CAN-06` Fase 1, `RNF-USA-04`): diagnóstico de agenda (itens, auto-IDs, erros de parser, avisos, conflitos de sync) e invólucro fino sem credenciais (`ajuda`, `/ajuda`, `/agenda`, `/perfil`, `/undo`, `/audio`, `/sair`). |
| `tests/test_nfr.py` | Requisitos Não Funcionais (`docs/REQUISITOS_NAO_FUNCIONAIS.md` v0.2): `RNF-SEG-04/06/08` (`SecretStr`, `.gitignore`/`.env.example`, conjunto fechado de tools, dado adversarial, injeção `\|`/`\n`, path traversal, logs sem PII), `RNF-PRI-03` (minimização enviada à IA), `RNF-DAD-01/02/04/05` (escrita atômica + rollback, 20 workers sob `asyncio.Lock`, trilha *append-only* sem texto cru do usuário), `RNF-DIS-07` (arquivo corrompido total/parcial), `RNF-IA-01/02/03` (virada de ano, validação de tipos/ausentes/limites, integridade do corpus de 22 casos críticos), `RNF-DES-03`/`RNF-ESC-01` (1.000 itens em `< 5 s`, áudio não-bloqueante), `RNF-MAN-01/02/04` (AST de dependências unidirecionais e zero chamadas diretas ao relógio fora de `config.py`, falha rápida) e `RNF-IMP-02/03` (troca de horário de verão, zero offset fixo, Markdown implícito vs. SQLite ISO-8601 e modo simulação sem credenciais). |
| `tests/eval_llm.py` | **Avaliação sob demanda contra Gemini API real** (fora do `pytest` padrão): 22 casos críticos em pt-BR (6 informais, datas relativas, virada de mês/ano, ambiguidade `"sexta"` numa sexta e horários vagos, CRUD completo, `perfil.md` read-only e *prompt injection*). Suporta `--cases`, `--concurrency` e `--delay`. |

---

## 4. Rastreabilidade Requisito → Cobertura (Fase 1)

### 4.1 Requisitos Funcionais (`RF-*`)

| Requisito | Status | Cobertura Atual | Lacuna Conhecida (se houver) |
| :--- | :---: | :--- | :--- |
| `RF-ITM-01..03` | Coberto | `test_markdown_repo.py`, `test_tools.py`, `test_brain.py` | Conversação multi-turno de esclarecimento depende de avaliação empírica com LLM |
| `RF-ITM-04` (eco de data) | Coberto | `test_tools.py` + empírico CLI | — |
| `RF-ITM-05` (passado / tardia) | Coberto | `test_tools.py` | — |
| `RF-ITM-06` (ID estável) | Coberto | `test_markdown_repo.py`, `test_tools.py` | — |
| `RF-ITM-07` (consulta) | Coberto | `test_tools.py` + empírico CLI | — |
| `RF-ITM-08` (concluir / ambiguidade) | Coberto | `test_tools.py`, `test_state_repo.py` | — |
| `RF-ITM-09` (adiar × remarcar) | Coberto | `test_tools.py` | — |
| `RF-ITM-10` (editar item) | Coberto | `test_markdown_repo.py`, `test_tools.py` | — |
| `RF-ITM-11` (cancelar item) | Coberto | `test_tools.py`, `test_state_repo.py` | — |
| `RF-ITM-12` / `RF-INT-05` (undo) | Coberto | `test_markdown_repo.py`, `test_state_repo.py`, `test_tools.py` + empírico CLI | — |
| `RF-ITM-13..14` (edição manual / erros visíveis) | Coberto | `test_markdown_repo.py`, `test_nfr.py` | — |
| `RF-PER-01..03` (perfil read-only / fallback) | Coberto | `test_markdown_repo.py`, `test_tools.py`, `test_brain.py` | — |
| `RF-CON-01..04` (tom / áudio / histórico / incerteza) | Coberto | `test_brain.py`, `test_state_repo.py` + empírico áudio `.ogg` | — |
| `RF-MET-01..02` (`metas.md`, base Fase 2) | Coberto | `test_markdown_repo.py`, `test_tools.py` | `RF-MET-03` (meta principal no briefing) entra na Fase 2 |

### 4.2 Requisitos Não Funcionais (`docs/REQUISITOS_NAO_FUNCIONAIS.md` v0.2 — Fase 1)

| Requisito | Status | Cobertura Atual | Lacuna / Escopo Futuro |
| :--- | :---: | :--- | :--- |
| `RNF-DAD-01` (escrita atômica) | Coberto | `test_nfr.py`, `test_markdown_repo.py` | — |
| `RNF-DAD-02` (serialização / edição externa) | Coberto | `test_nfr.py`, `test_markdown_repo.py` | — |
| `RNF-DAD-04` (trilha *append-only* sem msg crua) | Coberto | `test_nfr.py`, `test_state_repo.py` | Política de retenção de 90 dias entra na Fase 2 (`RNF-PRI-04`) |
| `RNF-DAD-05` (formato aberto determinístico) | Coberto | `test_markdown_repo.py` | — |
| `RNF-DIS-07` (falha segura leitura agenda) | Parcial | `test_nfr.py` (corrompido total/parcial sem sobrescrever) | Aviso proativo imediato no canal entra na Fase 2 |
| `RNF-SEG-04` (gestão de segredos) | Coberto | `test_nfr.py` | — |
| `RNF-SEG-06` (resistência a injeção / cancelamento ambíguo) | Coberto | `test_nfr.py`, `test_tools.py`, `test_markdown_repo.py` | Teste adversarial ponta a ponta com LLM real junto aos casos críticos (`RNF-IA-05`) |
| `RNF-SEG-08` (logs sem dados sensíveis) | Coberto | `test_nfr.py`, `test_brain.py` | Mascaramento de telefone do canal entra na Fase 2 |
| `RNF-PRI-03` (minimização enviada à IA) | Coberto | `test_nfr.py` | — |
| `RNF-IA-01..02` (datas / esquema estrito / limite 6) | Coberto | `test_nfr.py`, `test_tools.py`, `test_brain.py` | — |
| `RNF-USA-04` (vocabulário consistente / comando `ajuda`) | Coberto | `test_brain.py`, `test_cli.py` (`HELP_MESSAGE` determinístico, 0 chamadas LLM, formato WhatsApp) | — |
| `RNF-IA-03` / `RNF-USA-03` (20–25 casos críticos, ≥ 5 informais) | Parcial | Suíte pronta em `tests/eval_llm.py` (22 casos, 6 informais) + validação estrutural em `test_nfr.py` | Execução completa bloqueada por cota Free Tier (`gemini-4-hydrogen`: 20 req/dia); rodar em Paid Tier ou em lotes (`--cases`) após reset |
| `RNF-DES-03` / `RNF-ESC-01` (1.000 itens `< 5 s`) | Parcial | `test_nfr.py` (parser + async) | Incluir `rules.py` e não-sobreposição do scheduler na Fase 2 |
| `RNF-MAN-01..04` (modularidade / relógio / ≥ 90% / falha rápida) | Coberto | `test_nfr.py` + `tests/` (**95,7% em `app/`**, **95,3% em `markdown_repo.py`**) | — |
| `RNF-IMP-02..03` (HV + zero offset fixo / modo simulação) | Coberto | `test_nfr.py`, `test_cli.py`, `test_state_repo.py` | — |

---

## 5. Registro de Testes Empíricos por Fase

### Fase 1 — Core Local (CLI) — **Validada em 2026-12-06**

- **Ambiente:** Windows, Python `3.13.15` (`.venv`), `google-genai 3.7.0`, modelo **`gemini-4-hydrogen`** (Interactions API).
- **Unitários + RNFs + Lint:** `75 passed`, `ruff check app tests` sem erros, cobertura medida > **95%** em `app/`.

| Teste Empírico | Entrada | Resultado & Decisão Gerada |
| :--- | :--- | :--- |
| **Texto + Function Calling** | `"O que eu tenho na minha agenda?"` | `POST /v1/interactions` (`200 OK`) → `listar_itens` → resposta pt-BR cronológica separando itens com/sem hora e omitindo concluído. |
| **Áudio `.ogg` (Opus) pt-BR** | Áudio `.ogg` (`libopus`, 16kHz, mono, 24kbps — padrão WhatsApp): *"O que eu tenho na minha agenda essa semana?"* | `200 OK` nativo + `listar_itens(periodo="semana")` + resumo do entendimento (`RF-CON-02`). **Decisão fechada:** Fase 2 **não** precisará de `ffmpeg` no Docker. |
| **Escrita + `/undo` no CLI** | `"Anota consulta oftalmologista na sexta-feira dia 11 de dezembro as 14h"` → `/agenda` → `/undo` → `/agenda` | Eco exato (`RF-ITM-04`), escrita atômica com `^block_id` (5 → 6 itens) e reversão limpa via `/undo` (6 → 5 itens). |

### Fase 0 — Decisão de Canal — **Fechada em 2026-12-06**
- [x] Canal primário definido como **Telegram Bot API oficial** (dispensa teste de 7 dias da Evolution API; WhatsApp permanece como adaptador opcional futuro via `adapters/channel.py`).
- [x] Sincronização do vault definida como **Syncthing** (`RNF-IMP-04` / `N-03`).

### Fase 2 — Proatividade + Canal em Docker *(Pendente)*
- [ ] Testes determinísticos de `rules.py` com relógio injetado: escadas por tipo, teto de 2 tentativas, janela de silêncio, catch-up consolidado (simulação de 2h de queda com 10 alertas → 1 mensagem) e ordem `enviar → registrar` (falha de envio não consome alerta).
- [ ] Testes de atalhos curtos (`"ok"`, `"feito"`, `"30"`) via `last_alert` e validade de 2h.
- [ ] Testes de segurança do webhook (`WEBHOOK_SECRET` + whitelist `RF-ACE-01`).

### Fase 3 — Polimento e Produção 24/7 *(Pendente)*
- [ ] Testes de recorrência (`rrule`, dia 31 em meses menores, exceção em ocorrência única) e heartbeat externo.
