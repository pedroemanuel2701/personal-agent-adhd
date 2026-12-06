# Pharos — Personal Agent (ADHD)

**Pharos** é um assistente pessoal proativo em Python para organização de **compromissos, boletos, tarefas e metas**, projetado para reduzir esquecimentos e cegueira temporal no TDAH.

Ele **vai atrás de você** (lembretes com teto de insistência, briefing matinal e check-in noturno), aceita mensagens curtas e áudio via WhatsApp/Telegram e mantém seus dados legíveis em arquivos Markdown compatíveis com **Obsidian**.

---

## Status Atual

- **Fase atual:** Arquitetura e especificação concluídas — pronto para iniciar a **Fase 1 (Core Local / CLI)** e a **Fase 0 (validação de canal em paralelo)**.

---

## Mapa da Documentação

| Documento | Conteúdo |
| :--- | :--- |
| [`ARCHITECTURE.md`](./ARCHITECTURE.md) | Desenho técnico, stack Python (`FastAPI`, `APScheduler`, `google-genai`, `SQLite`), privacidade e roadmap. |
| [`docs/REQUISITOS_FUNCIONAIS.md`](./docs/REQUISITOS_FUNCIONAIS.md) | Regras de negócio, princípios para TDAH, escadas de alerta, rituais e escopo. |
| [`docs/SPEC_AGENDA.md`](./docs/SPEC_AGENDA.md) | Contrato formal de leitura/escrita do `agenda.md` (tipos, status, block IDs `^xxxxxx` e validação). |
| [`AGENTS.md`](./AGENTS.md) | Instruções operacionais para agentes de IA e skills configuradas no ambiente. |
| [`.env.example`](./.env.example) e [`vault.example/`](./vault.example/) | Modelos públicos fictícios de configuração e vault do Obsidian. |

---

## Privacidade (Repositório Público)

Este repositório contém **apenas código, documentação e exemplos fictícios**. Segredos (`.env`), vault pessoal (`vault/`), banco operacional (`data/*.db`) e logs nunca são versionados.

---

## Licença

Distribuído sob a licença [MIT](./LICENSE).
