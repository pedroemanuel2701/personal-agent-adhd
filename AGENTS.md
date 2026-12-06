# AGENTS.md — Guia para Agentes de IA

Este arquivo orienta qualquer agente de IA (ou nova sessão) trabalhando neste repositório.

## 1. Leitura Obrigatória Antes de Codar

Antes de propor mudanças ou escrever código, leia:
1. [`ARCHITECTURE.md`](./ARCHITECTURE.md) — arquitetura, limites de escopo por fase e decisões fechadas.
2. [`docs/SPEC_AGENDA.md`](./docs/SPEC_AGENDA.md) — contrato exato do `agenda.md` (parser estrito, block IDs `^xxxxxx`, escrita atômica).
3. [`docs/REQUISITOS_FUNCIONAIS.md`](./docs/REQUISITOS_FUNCIONAIS.md) — regras de negócio e princípios para TDAH.
4. [`docs/REQUISITOS_NAO_FUNCIONAIS.md`](./docs/REQUISITOS_NAO_FUNCIONAIS.md) — desempenho, resiliência, segurança, privacidade, qualidade de IA e operação.
5. [`docs/TESTES.md`](./docs/TESTES.md) — estratégia de testes, lacunas conhecidas e registro empírico por fase.

## 2. Regras Inegociáveis do Projeto

- **Git (commit e push):** **Nunca** execute `git commit` nem `git push` (especialmente na `main`) por conta própria. Só commite ou dê push quando o usuário pedir explicitamente.
- **Privacidade (repositório público):** Nunca commite `.env`, chaves de API, números de telefone reais, `vault/`, `data/` ou arquivos `.db`/`.sqlite*`. Use sempre `.env.example` e `vault.example/` com dados fictícios.
- **Logs sem PII:** Nunca logue corpo de mensagens do usuário, valores de boletos, tokens ou headers de autenticação.
- **Simplicidade (anti-over-engineering):** Monólito modular em Python rodando em **1 único worker do uvicorn** (para não duplicar o `APScheduler`). Não introduza Redis, Celery, filas distribuídas ou microserviços.
- **Nada se perde em silêncio:** Linhas inválidas em `.md` e arquivos de conflito (`*.sync-conflict*`) devem sempre gerar aviso visível. Em alertas, usar ordem `enviar → registrar` (*at-least-once*).
- **Timezone explícito:** Sempre `zoneinfo.ZoneInfo("America/Sao_Paulo")`. Injete `now` nas funções de `rules.py` para manter testes determinísticos.
- **`perfil.md` é read-only para a LLM no MVP:** O agente lê preferências, mas não altera `perfil.md`.
- **Verificação:** Sempre escreva/rode testes unitários (`pytest`) para mudanças em parser, regras de alerta e estado SQLite.

---

## 3. Agent Skills Configuradas no Ambiente

Skills instaladas globalmente para apoiar o desenvolvimento:

| Skill | Pacote / Origem | Papel no Projeto |
| :--- | :--- | :--- |
| `improve-codebase-architecture` | `mattpocock/skills@improve-codebase-architecture` | Manter o monólito modular, desacoplado e simples. |
| `fastapi` | `fastapi/fastapi@fastapi` | Padrões oficiais de rotas assíncronas, lifespan e webhooks. |
| `python-background-jobs` | `wshobson/agents@python-background-jobs` | Boas práticas para o Motor Proativo (scheduler, retries e idempotência). |
| `obsidian-markdown` | `obsidianmd/obsidian-skills@obsidian-markdown` | Sintaxe oficial do Obsidian (incluindo block IDs `^xxxxxx`) para `agenda.md`, `metas.md` e `perfil.md`. |
| `docker-compose-patterns` | `docker/skills@docker-compose-patterns` | Orquestração local/VPS de FastAPI + Evolution API via Docker Compose. |
| `gemini-api-dev` | *(Plugin Gemini API já instalado)* | Uso do SDK `google-genai` (texto, áudio e *Function Calling*). |
