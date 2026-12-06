# Pharos — Assistente Pessoal Proativo (TDAH)

Documentação consolidada de arquitetura e roadmap para um agente pessoal focado em organização de compromissos, horários, boletos e metas, com comunicação ativa via WhatsApp/Telegram e memória legível em Markdown (Obsidian).

- **Status:** Fase 1 concluída e validada (pronto para Fase 0 / Fase 2)
- **Documentos relacionados:** `docs/REQUISITOS_FUNCIONAIS.md`, `docs/SPEC_AGENDA.md`, `AGENTS.md`
- **Próximo passo:** Iniciar Fase 2 (motor proativo `rules.py`, atalhos curtos, rituais e canal em Docker) em paralelo à validação de canal da Fase 0

---

## 1. Objetivo e Princípios

- **Proatividade acima de tudo:** O agente vai atrás do usuário (lembretes, cobranças, briefing matinal e check-in noturno), em vez de esperar o usuário lembrar de abrir um app.
- **Zero fricção:** Interação por texto, respostas curtas determinísticas (`"ok"`, `"feito"`, `"30"`) e áudio.
- **Memória transparente:** Dados de vida, agenda e metas armazenados em arquivos `.md` compatíveis com Obsidian.
- **Falhas visíveis, nunca silenciosas:** Um lembrete perdido ou uma linha descartada em silêncio é a pior falha possível para este produto.
- **Simplicidade operacional:** Monólito modular em Python rodando em um único worker assíncrono.

---

## 2. Visão Geral da Arquitetura

```text
                  ┌─────────────────────────────┐
                  │   WhatsApp / Telegram       │
                  └──────────────┬──────────────┘
                                 │ texto / áudio
                                 ▼
                  ┌─────────────────────────────┐
                  │   Canal (Evolution API /    │
                  │   Telegram Bot API)         │
                  └──────┬───────────────▲──────┘
             webhook     │               │ REST (httpx)
                         ▼               │
┌────────────────────────┴───────────────┴────────────────────────┐
│              FastAPI (1 único worker uvicorn)                   │
│                                                                 │
│  ┌──────────────────────┐         ┌──────────────────────────┐  │
│  │   Motor Reativo      │         │     Motor Proativo       │  │
│  │  (POST /webhook)     │         │ (APScheduler - 1 em 1m)  │  │
│  │  + Atalhos curtos    │         │ + Heartbeat externo      │  │
│  └──────────┬───────────┘         └────────────┬─────────────┘  │
│             │                                  │                │
│             └──────────────┬───────────────────┘                │
│                            ▼                                    │
│                  ┌───────────────────┐                          │
│                  │   Agent Service   │◄────► LLM (Gemini API)   │
│                  │  (Tools + Prompt) │      (texto/áudio/tools) │
│                  └─────────┬─────────┘                          │
│                            │                                    │
│             ┌──────────────┴──────────────┐                     │
│             ▼                             ▼                     │
│  ┌─────────────────────┐       ┌─────────────────────┐          │
│  │  Obsidian / .md     │       │   SQLite (Estado)   │          │
│  │ (agenda, metas,     │       │ (alertas enviados,  │          │
│  │  perfil)            │       │  snooze, undo log,  │          │
│  └─────────────────────┘       │  último alerta,     │          │
│                                │  histórico curto)   │          │
│                                └─────────────────────┘          │
└─────────────────────────────────────────────────────────────────┘
```

---

## 3. Stack Tecnológica (Python)

| Camada | Tecnologia | Motivo / Diretriz |
| :--- | :--- | :--- |
| **API & Runtime** | `FastAPI` + `uvicorn` (**1 worker**) | Assíncrono, leve e com validação Pydantic. **Obrigatório rodar com 1 único worker** para não duplicar o scheduler. |
| **Scheduler (Proatividade)** | `APScheduler` (`AsyncIOScheduler`) | Roda no *lifespan* do FastAPI, sem exigir Redis/Celery. |
| **IA (Texto, Áudio e Tools)** | `google-genai` (Gemini API) | Suporte a *Function Calling* e multimodalidade. Validar áudio `.ogg`/Opus em pt-BR na Fase 1 (usar `ffmpeg` no Docker se necessário). |
| **Canal de Mensagens** | `adapters/channel.py` (Evolution API / Telegram) | Interface desacoplada por canal. **Fixar versão da imagem Docker da Evolution API** (evitar regressões/mudanças de licença) e usar chip secundário. Canal primário definitivo decidido após validação da Fase 0. |
| **Client HTTP** | `httpx` | Chamadas assíncronas para Evolution API / Telegram / Heartbeat. |
| **Configuração & Validação** | `Pydantic` + `pydantic-settings` | Tipagem forte e leitura limpa de `.env`. |
| **Estado Operacional** | `sqlite3` / `SQLModel` | Persistência local leve para estado interno do robô. |
| **Observabilidade** | `healthchecks.io` ou `ntfy` | Heartbeat externo em canal independente do WhatsApp. |

---

## 4. Estratégia de Armazenamento Híbrido (`.md` + `SQLite`)

### 4.1 Arquivos `.md` (Vault do Obsidian — Fonte de Verdade Humana)
- `agenda.md`: Itens com **tipo explícito** (`compromisso`, `boleto`, `tarefa`) e **block ID estável** nativo do Obsidian (`^a1b2c3`) ao final da linha.
  - Exemplo: `- [ ] Pagar Internet | 2026-12-10 18:00 | boleto ^a1b2c3`
  - Itens adicionados manualmente sem ID recebem um `^id` automaticamente na próxima leitura.
  - **Parser estrito e visível:** Linhas mal formatadas nunca são descartadas em silêncio — são reportadas no próximo briefing (*"não entendi a linha 14"*).
- `metas.md`: Metas da semana/mês com prazo e status.
- `perfil.md`: Preferências pessoais (horários dos rituais, janela de silêncio, tom de voz). **Somente leitura para a LLM no MVP** (editado apenas pelo humano no Obsidian).

### 4.2 SQLite (Memória Operacional do Agente)
- `sent_alerts`: Registro de alertas já disparados, indexados pelo **block ID** (nunca pelo título/slug, para não quebrar se o item for renomeado no Obsidian).
- `snooze_until`: Adiamentos ativos por item.
- `last_alert`: Referência do último alerta enviado, permitindo respostas curtas determinísticas (`"ok"`, `"feito"`, `"30"`) sem chamar a LLM.
- `undo_log`: Histórico de escritas do agente (`block_id`, `previous_line`, `new_line`). Antes de desfazer, valida se a linha atual ainda é igual a `new_line` para não sobrescrever edições manuais recentes.
- `conversation_history`: Janela curta (últimas 10–15 mensagens) para contexto conversacional.

### 4.3 Escrita Segura, Sincronização e Backup
- **Escrita atômica:** `asyncio.Lock` no backend + escrita em arquivo temporário seguida de `os.replace`.
- **Sincronização do vault (VPS ↔ Obsidian):** Definir mecanismo antes da Fase 2 (ex.: Syncthing). Como sync distribuído tem latência, o `markdown_repo.py` deve **detectar arquivos de conflito** (ex.: `*.sync-conflict*`) e alertar no próximo briefing.
- **Backup periódico obrigatório:** Versionamento de arquivos (Syncthing) ou snapshot git via cron na VPS para proteger contra corrupção/exclusão acidental.

---

## 5. Estrutura de Pastas

```text
personal-agent-adhd/
├── pyproject.toml            # Dependências, pytest e configuração do projeto Python
├── docker-compose.yml        # FastAPI (1 worker) + Evolution API (versão fixada, rede interna)
├── .env.example              # Modelo público com placeholders (NUNCA commitar o .env real)
├── .gitignore                # Bloqueia .env, vault/, data/, *.db, *.sqlite3, logs/
├── AGENTS.md                 # Configuração de Agent Skills do ambiente de dev
├── ARCHITECTURE.md           # Este documento
├── docs/
│   ├── REQUISITOS_FUNCIONAIS.md
│   └── SPEC_AGENDA.md        # Contrato formal de leitura/escrita do agenda.md
├── vault.example/            # Exemplos fictícios para documentação e testes (versionado)
│   ├── agenda.md
│   ├── metas.md
│   └── perfil.md
├── vault/                    # [IGNORADO NO GIT] Seu vault real (ou montado via VAULT_DIR)
├── data/                     # [IGNORADO NO GIT] SQLite com estado e histórico real (via DATA_DIR)
├── tests/                    # Testes unitários (parser, rules.py com relógio injetado, undo)
└── app/
    ├── main.py               # Inicializa FastAPI + Scheduler (lifespan)
    ├── config.py             # Settings (Pydantic lendo tudo de variáveis de ambiente)
    ├── api/
    │   └── webhook.py        # Recebe eventos do canal (validação de token + whitelist)
    ├── agent/
    │   ├── brain.py          # Orquestra chamada à LLM + injeção de now/TZ + histórico
    │   ├── prompts.py        # System prompt (personalidade, confirmação de datas, regras TDAH)
    │   └── tools.py          # Tools CRUD (agenda.md, metas.md, snooze, undo; perfil.md read-only)
    ├── proactive/
    │   ├── scheduler.py      # Jobs: checagem 1m, rituais (via perfil.md), heartbeat externo
    │   └── rules.py          # Regras determinísticas (injeção de `now`, silêncio, escadas, catch-up)
    ├── repositories/
    │   ├── markdown_repo.py  # Parser estrito, escrita atômica, detecção de conflitos de sync
    │   └── state_repo.py     # SQLite (sent_alerts, snooze, last_alert, undo_log, histórico)
    └── adapters/
        ├── channel.py        # Interface abstrata de canal (texto + áudio; botões opcionais)
        ├── whatsapp.py       # Implementação Evolution API
        └── telegram.py       # Implementação Telegram Bot API (fallback / debug / alternativa)
```

---

## 6. Funcionamento dos Dois Motores

### 6.1 Motor Proativo (Determinístico + Rituais)
1. **Checagem determinística (a cada 1 min, custo zero de IA, com relógio `now` injetado para testes):**
   - **Políticas e escada fixa por tipo** (centralizadas em um dicionário de constantes em `rules.py` na Fase 2; configuráveis via `perfil.md` na Fase 3):
     - **Compromisso (hora marcada):** Escala **pré-evento** (ex.: 1h e 15 min antes); no máximo pergunta de fechamento no check-in noturno.
     - **Boleto (vencimento):** Aviso na véspera e no dia; cobrança insistente pós-aviso (ex.: +30 min, com limite máximo de tentativas).
     - **Tarefa (sem hora fixa):** Entra no briefing e no check-in; insistência leve ou configurável para críticas.
     - Itens não confirmados após o limite entram no próximo briefing como `"não confirmado"`.
   - **Janela de silêncio:** Lida do `perfil.md` e aplicada em `rules.py` a todo alerta (salvo exceções explícitas).
   - **Catch-up consolidado:** Após downtime, envia **uma única mensagem consolidada** com os itens perdidos em vez de disparar uma rajada de alertas atrasados.
   - **Ordem `enviar → registrar` (*at-least-once*):** Envia a mensagem primeiro e só registra em `sent_alerts` após sucesso. Falha no envio não consome o alerta (um duplicado raro é aceitável; perder um aviso não).
2. **Rituais fixos + IA:**
   - Horários lidos de `perfil.md` (ex.: briefing matinal e check-in noturno — nada hardcoded).
   - Inclui avisos de linhas inválidas no `agenda.md` e eventuais arquivos de conflito do vault.

### 6.2 Motor Reativo (Webhook + Atalhos + Tools)
1. `POST /webhook` valida o token secreto e a **whitelist do remetente** (apenas seu número/ID autorizado).
2. **Camada de atalhos determinísticos (sem LLM):** Se a mensagem for curta (`"ok"`/`"vi"` para **ciência**, `"feito"`/`"paguei"` para **conclusão**, `"30"`/`"adia 1h"` para **adiamento**) e houver um `last_alert` recente no SQLite, executa a ação diretamente com latência zero.
3. **Processamento via LLM (`google-genai`):**
   - Injeta data, hora e timezone atuais (`America/Sao_Paulo`) em todo prompt.
   - **Confirmação explícita:** Toda criação/edição ecoa a data interpretada na resposta (*"Anotado: sexta, 11/12 às 18h"*).
   - **Desambiguação obrigatória:** Se uma busca casar com mais de um item, pergunta ao usuário em vez de escolher sozinho.
   - **Paliativo de recorrência (pré-Fase 3):** Ao concluir um item do tipo `boleto`, pergunta se deseja criar o do próximo mês.
   - **Tools principais:** `criar_item`, `listar_itens`, `editar_item`, `concluir_item`, `cancelar_item`, `adiar_lembrete`, `desfazer_ultima_acao`, `atualizar_meta`, `ler_perfil`.

---

## 7. Segurança, Observabilidade e Privacidade (Repositório Público)

- **Zero segredos e zero dados pessoais no Git:**
  - Todas as chaves e identificadores sensíveis (`GEMINI_API_KEY`, `EVOLUTION_API_KEY`, `WEBHOOK_SECRET`, `TELEGRAM_BOT_TOKEN`, `ALLOWED_USER_PHONE`, `HEALTHCHECK_URL`) são lidos exclusivamente via variáveis de ambiente (`pydantic-settings`).
  - O repositório versiona apenas `.env.example` e `vault.example/` com dados fictícios. `.env`, `vault/`, `data/`, `*.db`, `*.sqlite3` e `logs/` ficam bloqueados no `.gitignore`.
  - Em uso real, `VAULT_DIR` e `DATA_DIR` apontam para diretórios fora do versionamento (ou volumes Docker dedicados).
- **Travas anti-vazamento acidental:** Ativar **Secret Scanning + Push Protection** no GitHub (gratuito em repos públicos) e configurar `gitleaks` / `pre-commit` localmente para impedir commits acidentais de tokens.
- **Logs sem PII nem segredos:** Em produção, registrar apenas metadados operacionais (`block_id`, tipo do item, status de envio) — nunca logar corpo de mensagens, valores de boletos, headers de autenticação ou tokens.
- **Rede isolada:** A Evolution API **nunca** é exposta publicamente; apenas o webhook do FastAPI fica acessível externamente atrás de TLS.
- **Heartbeat externo:** Um job periódico envia ping para `healthchecks.io` (ou `ntfy`) em um canal diferente do WhatsApp. Se o container ou a sessão cair, o alerta chega por fora.
- **Privacidade dos dados na IA:** Como trafegam dados financeiros (boletos) e eventualmente de saúde, verificar os termos do plano Gemini utilizado (preferir plano/tier sem uso de dados para treinamento).
- **Timezone explícito:** `zoneinfo.ZoneInfo("America/Sao_Paulo")` em todo o código e `TZ=America/Sao_Paulo` no Docker.

---

## 8. Roadmap de MVP

- [ ] **Fase 0 — Validação de canal (em paralelo à Fase 1; portão para a Fase 2):**
  - Cron mínimo disparando 1 mensagem proativa/dia na Evolution API (imagem Docker com versão fixada) por ~1 semana para medir estabilidade de sessão.
  - Decidir canal primário definitivo (WhatsApp vs. Telegram) com base nos dados reais.
- [x] **Fase 1 — Core Local (CLI):**
  - Especificação e parser estrito do `agenda.md` (tipos + block IDs `^xxxxxx`).
  - `markdown_repo.py` com escrita atômica e detecção de conflitos; `state_repo.py` com SQLite (`undo_log` validado por block ID).
  - Tools básicas (`agenda.md`, `metas.md`, `perfil.md` read-only) com `now`/TZ injetados, eco de data e desambiguação.
  - Teste empírico enviando áudio `.ogg` (Opus 16kHz mono) em pt-BR ao Gemini — **validado nativamente (sem necessidade de `ffmpeg` na Fase 2)**.
- [ ] **Fase 2 — Proatividade + Canal em Docker:**
  - `rules.py` com relógio injetável, escada fixa por tipo, janela de silêncio, catch-up consolidado e ordem `enviar → registrar`.
  - Atalhos determinísticos (`"ok"`, `"feito"`, `"30"`) via `last_alert`.
  - Rituais (horários via `perfil.md`) + paliativo *"criar boleto do próximo mês?"*.
  - Integração com o canal escolhido via `adapters/channel.py` em `docker-compose.yml` (1 worker uvicorn + Evolution API isolada).
  - Suporte a áudio nativo (`audio/ogg` Opus direto no Gemini, sem `ffmpeg`, conforme decisão da Fase 1).
- [ ] **Fase 3 — Polimento e Produção 24/7:**
  - Recorrência com `python-dateutil` (`rrule`) e regras de modelagem definidas.
  - Escadas de escalonamento configuráveis via `perfil.md`.
  - Deploy 24/7 com backup periódico obrigatório do vault e heartbeat externo (`healthchecks.io` / `ntfy`).

---

## 9. Resultados de Testes por Fase

### 9.1 Fase 1 — Core Local (CLI)

- **Data de validação:** 2026-12-06
- **Ambiente:** Windows, Python `3.13.15` (`.venv`), `google-genai 3.7.0`, `pydantic 2.14.4`, `pydantic-settings 2.16.4`, `pyyaml 6.0.4`, `tzdata`, `pytest 9.2.0`, `pytest-asyncio 1.5.0`, `ruff 0.17.6`.
- **Status:** **Concluída e validada** (unitários, lint e testes ponta a ponta de texto e áudio `.ogg` com API real).

#### Decisões Arquiteturais Consolidadas na Fase 1

1. **Interactions API + Modelo Atual (`gemini-4-hydrogen`):**
   - Implementação sobre a **Interactions API** (`client.interactions.create` + schema `steps` com `function_call` e `function_result`) do SDK `google-genai >= 3.5.0`.
   - Modelo padrão atualizado de `gemini-2.5-flash` (legado/depreciado) para **`gemini-4-hydrogen`** em `app/config.py` e `.env.example`.
2. **Áudio `.ogg` (Opus) Nativo — Dispensa `ffmpeg` na Fase 2:**
   - O teste empírico confirmou que o `gemini-4-hydrogen` aceita `audio/ogg` (Opus 16kHz mono 24kbps, padrão de áudio do WhatsApp) diretamente em base64 na Interactions API, compreende português do Brasil e dispara *Function Calling* no mesmo fluxo.
   - **Impacto arquitetural:** o container da Fase 2 permanece mais leve e simples, sem dependência de transcodificação via `ffmpeg`.
3. **Timezone Determinístico Multiplataforma:**
   - Inclusão de `tzdata` como dependência explícita em `pyproject.toml` para garantir funcionamento consistente de `zoneinfo.ZoneInfo("America/Sao_Paulo")` tanto em Windows quanto em Linux/Docker.
   - Injeção de `clock` (`Callable[[], datetime]`) em `AgentToolkit` e `AgentBrain`, mantendo toda a lógica temporal testável de forma determinística.
4. **Privacidade e Segurança desde o MVP Local:**
   - Segredos modelados com `pydantic.SecretStr` em `app/config.py`; `.env` verificado fora do rastreamento Git.
   - Logs em `app/agent/brain.py` registram apenas metadados (`tool_call name=...`), sem corpo de mensagens, valores ou credenciais.

#### Módulos Implementados

| Arquivo | Responsabilidade Arquitetural |
| :--- | :--- |
| `pyproject.toml` | Empacotamento editável, dependências de runtime/dev, configuração `pytest` (`asyncio_mode = "auto"`) e `ruff`. |
| `app/config.py` | `Settings` (`pydantic-settings`), `TZ_SP` (`America/Sao_Paulo`), `now_sp()` e caminhos de `vault/` e `data/state.sqlite3`. |
| `app/models.py` | Modelos Pydantic de domínio (`AgendaItem`, `GoalItem`, `UserProfile`, `ParseError`, `ParseWarning`, `UndoRecord`, `UndoResult`) e serialização canônica para Markdown. |
| `app/repositories/markdown_repo.py` | Parser estrito de `agenda.md` e `metas.md` (ordem flexível pós-título, `^block_id` automático, detecção de IDs duplicados e linhas inválidas visíveis), leitura *read-only* de `perfil.md` com fallback seguro, escrita atômica (`asyncio.Lock` + temp file + `os.replace`), detecção de `*.sync-conflict*` e `apply_undo` validado por `^block_id`. |
| `app/repositories/state_repo.py` | Persistência SQLite (modo `WAL`) para `undo_log`, `snooze_until` (com contagem de adiamentos), `sent_alerts`, `last_alert` e `conversation_history` (janela curta). |
| `app/agent/tools.py` | `AgentToolkit` com 10 tools (`criar_item`, `listar_itens`, `editar_item`, `concluir_item`, `cancelar_item`, `adiar_lembrete`, `desfazer_ultima_acao`, `listar_metas`, `atualizar_meta`, `ler_perfil`), eco explícito de data/dia da semana (`RF-ITM-04`), bloqueio de datas passadas sem confirmação (`RF-ITM-05`), aviso de janela de silêncio (`RF-LEM-06`) e desambiguação obrigatória (`RF-ITM-08`). |
| `app/agent/prompts.py` | `build_system_prompt` com injeção de data, dia da semana, hora, fuso `America/Sao_Paulo`, janela de silêncio e diretrizes de comunicação para TDAH (`RF-CON-01`, `RF-CON-04`, `RF-PER-02`). |
| `app/agent/brain.py` | `AgentBrain` orquestrando `google-genai` (`interactions.create`), loop de *Function Calling* (até 6 rodadas), histórico curto e suporte a entrada de texto (`process_text`) e áudio (`process_audio_file`). |
| `app/cli.py` | Interface CLI local (`python -m app.cli`) com diagnósticos de parser/conflitos e comandos `/agenda`, `/perfil`, `/undo`, `/audio <arquivo.ogg>` e `/sair`. |

#### Testes Automatizados e Qualidade de Código

- **Suíte `pytest -v`:** **15/15 aprovados** em ~1,25s (zero warnings).
  - `tests/test_markdown_repo.py` (6 testes):
    - Parsing sem erros de `vault.example/` (`agenda.md`, `metas.md`, `perfil.md`).
    - Ordem flexível de segmentos, preservação de cabeçalhos/comentários/notas, aviso de `recorrencia:` e atribuição automática de `^block_id`.
    - Detecção visível de todas as classes de linhas inválidas de `SPEC_AGENDA.md §3` e de `^block_id` duplicado.
    - Detecção de arquivos `*.sync-conflict*` sem sobrescrevê-los ou apagá-los.
    - Escrita atômica (`create`/`update`), imutabilidade do `^block_id` e validação de `apply_undo` (aceita quando intacto; recusa com diagnóstico após edição manual).
    - Fallback seguro de `perfil.md` ausente ou com campos inválidos, e herança de `silencio_inicio`/`silencio_fim` a partir de `dormir`/`acordar`.
  - `tests/test_state_repo.py` (4 testes):
    - Ciclo de vida de `undo_log`, contador incremental e limpeza de `snooze_until`, idempotência/reset de `sent_alerts` e janela deslizante cronológica de `conversation_history`.
  - `tests/test_tools.py` (5 testes):
    - Eco explícito de data/dia da semana e bloqueio de datas no passado sem confirmação.
    - Aviso de criação tardia (`<= 60 min`) e alerta de horário dentro da janela de silêncio.
    - Desambiguação obrigatória (`status="ambiguous"`) em buscas com múltiplos itens e idempotência ao concluir item já concluído.
    - Separação entre adiar (`adiar_lembrete` não altera data do `.md`, bloqueia adiamento após vencimento e avisa no 3º adiamento) vs. remarcar.
    - Reversão via `desfazer_ultima_acao` e garantia de que `perfil.md` é estritamente *read-only* para a LLM.
- **Linter `ruff check app tests`:** **All checks passed!** (0 erros).

#### Testes Empíricos Ponta a Ponta (API Real Gemini + `vault.example/`)

| Cenário | Entrada | Execução Observada | Resultado |
| :--- | :--- | :--- | :--- |
| **Texto + Function Calling** | `"O que eu tenho na minha agenda?"` | `POST /v1/interactions` (`200 OK`) → `tool_call name=listar_itens` → `POST /v1/interactions` (`200 OK`). | **Aprovado:** listou pendentes em ordem cronológica separando itens com hora e sem hora (`RF-ITM-07`), omitiu item já concluído, respondeu em pt-BR curto e com 1 pergunta ao final (`RF-CON-01`). |
| **Áudio `.ogg` (Opus) pt-BR** | Áudio `.ogg` (codec `libopus`, 16kHz, mono, 24kbps — padrão WhatsApp) com fala em pt-BR: *"O que eu tenho na minha agenda essa semana?"* | `POST /v1/interactions` (`200 OK`) com payload `audio/ogg` nativo → `tool_call name=listar_itens` (filtro semanal) → `POST /v1/interactions` (`200 OK`). | **Aprovado:** áudio compreendido nativamente sem `ffmpeg`, devolveu resumo do que entendeu (`RF-CON-02`) e filtrou apenas os itens da semana corrente. |
| **Escrita + `/undo` no CLI** | `"Anota consulta oftalmologista na sexta-feira dia 11 de dezembro as 14h"` → `/agenda` → `/undo` → `/agenda` | `POST /v1/interactions` (`200 OK`) → `tool_call name=criar_item` (escrita atômica em `vault/agenda.md` com `^hjw39t`) → reversão via `/undo` validada por `^block_id`. | **Aprovado:** retornou eco exato (`RF-ITM-04`), gravou linha canônica em `agenda.md` (5 → 6 itens) e o `/undo` reverteu com sucesso ao estado original (6 → 5 itens). |
