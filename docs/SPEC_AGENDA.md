# Especificação do Contrato — `agenda.md`

- **Versão:** 1.0 (Fase 1 — Core Local)
- **Compatibilidade:** Obsidian Markdown (incluindo *block IDs* nativos `^xxxxxx`)
- **Timezone:** `America/Sao_Paulo` (fixo)

Este documento define o formato exato das linhas de `agenda.md` e as regras de leitura, validação e escrita usadas por `markdown_repo.py`, `rules.py` e `tools.py`.

---

## 1. Estrutura do Arquivo

O arquivo `agenda.md` é um documento Markdown comum do Obsidian.

- **Linhas ignoradas pelo parser (não geram erro):**
  - Linhas em branco.
  - Cabeçalhos (`#`, `##`, `###`).
  - Citações / notas (`> ...`) e comentários HTML (`<!-- ... -->`).
  - Linhas que **não** começam com marcador de checkbox (`- [ ]`, `- [x]`, `- [X]`, `- [-]`).
- **Linhas processadas como item:**
  - Qualquer linha que comece com `- [ ]`, `- [x]`, `- [X]` ou `- [-]`.
  - Se uma linha de checkbox não obedecer à gramática abaixo, **nunca é descartada em silêncio**: o parser registra um `ParseError(line_number, raw_line, reason)` para ser reportado no CLI (Fase 1) e no próximo briefing (Fase 2+).

---

## 2. Gramática da Linha de Item

```text
- [<status>] <titulo> | <tipo> [| <data_hora>] [| <extras>...] ^<block_id>
```

> **Ordem flexível de segmentos após o título:** para facilitar a edição manual no Obsidian, o parser identifica os segmentos separados por `|` de forma semântica (data/hora, tipo, valor, tags), exigindo apenas que o **título seja o primeiro segmento** e o **`^block_id` (quando presente) fique no final da linha**.

### 2.1 Status (checkbox)
| Marcador | Estado | Comportamento |
| :--- | :--- | :--- |
| `- [ ]` | `pendente` | Ativo; entra nas consultas, rituais e alertas. |
| `- [x]` ou `- [X]` | `concluido` | Concluído (ou pago, no caso de boleto); encerra alertas. |
| `- [-]` | `cancelado` | Cancelado sem apagar histórico; não gera alertas nem entra nas listas ativas. |

### 2.2 Tipos de Item (`tipo`)
Obrigatório (case-insensitive; normalizado em minúsculas na escrita):

| Tipo | Data/Hora obrigatória? | Regras específicas |
| :--- | :--- | :--- |
| `compromisso` | **Sim** (`YYYY-MM-DD HH:MM` ou `YYYY-MM-DD` com tag `dia-inteiro`) | Evento com horário marcado (ou dia inteiro). |
| `boleto` | **Sim** (`YYYY-MM-DD` ou `YYYY-MM-DD HH:MM` como hora-limite) | Sempre tratado como **crítico**. Aceita valor monetário opcional (ex.: `R$ 119,90`). |
| `tarefa` | **Não** (prazo opcional: `YYYY-MM-DD` ou `YYYY-MM-DD HH:MM`) | Tarefa comum por padrão; vira crítica apenas com a tag explícita `critica`. |

### 2.3 Formato de Data e Hora
- **Data + Hora:** `YYYY-MM-DD HH:MM` (24h, ex.: `2026-12-10 15:00`).
- **Somente Data:** `YYYY-MM-DD` (ex.: `2026-12-12`).
- Datas inválidas de calendário (ex.: `2026-02-30`) ou horários fora de `00:00`–`23:59` geram `ParseError`.

### 2.4 Extras Opcionais (segmentos separados por `|`)
- **Valor (boleto):** `R$ 119,90` (aceita ponto de milhar e vírgula decimal).
- **Flags (tags simples):**
  - `critica` — eleva uma `tarefa` para tarefa crítica.
  - `dia-inteiro` — indica compromisso de dia inteiro (sem hora).
  - `ignorar-silencio` — exceção explícita à janela de silêncio (`RF-LEM-06`).
- **Chave-valor opcional:**
  - `local: <texto>` (ex.: `local: Clínica Central`)
  - `obs: <texto>` (ex.: `obs: levar exames`)
- **Reservado para Fase 3 (recorrência):**
  - `recorrencia: <regra>` — se aparecer antes da Fase 3, o parser preserva o texto na escrita mas avisa que recorrência ainda não está ativa.

### 2.5 Identificador Estável (`^block_id`)
- Sintaxe nativa de *block ID* do Obsidian ao final da linha: `^` seguido de **6 caracteres alfanuméricos minúsculos** (`^[a-z0-9]{6}$`, ex.: `^a1b2c3`).
- **Geração automática:**
  - Todo item criado pelo agente recebe um `^block_id` único.
  - Itens adicionados manualmente pelo usuário sem `^block_id` recebem um automaticamente na primeira leitura (escrita atômica).
- **Imutabilidade:** Renomear título, remarcar data ou concluir o item **nunca altera** o `^block_id`.
- **Duplicidade:** Se duas linhas tiverem o mesmo `^block_id` (ex.: linha duplicada à mão no Obsidian), o parser **não sobrescreve em silêncio** — registra `ParseError` de ID duplicado para reporte ao usuário.

---

## 3. Exemplos Válidos e Inválidos

### Válidos (forma canônica gravada pelo agente)
```markdown
- [ ] Consulta Dentista | 2026-12-10 15:00 | compromisso | local: Clínica Centro ^a1b2c3
- [ ] Aniversário Mãe | 2026-12-18 | compromisso | dia-inteiro ^b2c3d4
- [ ] Pagar Internet | 2026-12-12 18:00 | boleto | R$ 119,90 ^d4e5f6
- [ ] Revisar currículo | 2026-12-14 | tarefa | critica ^g7h8i9
- [ ] Organizar mesa | tarefa ^j1k2l3
- [x] Pagar Conta de Luz | 2026-12-05 18:00 | boleto | R$ 145,00 ^m4n5o6
- [-] Ir ao evento X | 2026-12-09 19:00 | compromisso ^p7q8r9
```

### Inválidos (geram `ParseError` visível ao usuário)
```markdown
- [ ] Dentista sexta às 15h ^a1b2c3          # Falta tipo e data ISO
- [ ] Pagar Aluguel | boleto ^b2c3d4         # Boleto sem data de vencimento
- [ ] Reunião | 2026-12-10 | compromisso     # Compromisso sem hora e sem tag `dia-inteiro`
- [ ] Consulta | 2026-02-30 10:00 | compromisso ^c3d4e5  # Data inexistente
```

---

## 4. Regras de Escrita e Integridade (`markdown_repo.py`)

1. **Preservação do restante do arquivo:** Cabeçalhos, comentários, linhas em branco e ordem das seções do usuário são preservados intactos; o agente altera apenas a linha do `^block_id` alvo (ou adiciona novos itens ao final do arquivo / seção configurada).
2. **Escrita atômica:** Toda gravação ocorre sob `asyncio.Lock`, escrevendo em arquivo temporário no mesmo diretório e aplicando `os.replace`.
3. **Validação antes de desfazer (`undo_log`):** Ao executar `desfazer`, o repositório localiza o item pelo `^block_id` e confirma que a linha atual ainda é idêntica a `new_line`. Se divergir (edição manual posterior), recusa o undo e informa a diferença.
4. **Detecção de conflitos de sync:** Antes das leituras de briefing e das confirmações de escrita, verifica se há arquivos `*.sync-conflict*` no diretório do vault e expõe a lista para alerta ao usuário.
