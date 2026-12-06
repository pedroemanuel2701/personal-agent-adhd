# Life Agent — Requisitos Funcionais (Regras de Negócio)

- **Versão:** 0.1 (rascunho para validação)
- **Data:** 2026-12-05
- **Base:** `ARCHITECTURE.md` e `ARCHITECTURE_REVIEW.md` (incluindo o veredito e os contra-argumentos)
- **Escopo:** apenas **o que o sistema deve fazer** e **as regras que governam esse comportamento**. Tecnologia, infraestrutura e implementação estão fora deste documento.

---

## 1. Visão de Negócio

O Life Agent é um assistente pessoal proativo para **uma única pessoa com TDAH**. Ele ajuda a não esquecer compromissos, boletos, tarefas e metas: **vai atrás do usuário**, cobra quando necessário e permite registrar tudo por mensagem de texto ou áudio, sem abrir aplicativo.

### 1.1 Princípios de negócio

Estes princípios valem para todos os requisitos. Em caso de conflito ou dúvida, eles decidem.

| ID | Princípio | Significado prático |
| :-: | :--- | :--- |
| **RN-01** | **Proatividade** | O agente toma a iniciativa de avisar, cobrar e resumir. O usuário não precisa lembrar de perguntar. |
| **RN-02** | **Zero fricção** | Toda ação comum cabe em uma mensagem curta ou em um áudio. Responder a um alerta deve exigir o mínimo de esforço. |
| **RN-03** | **Nada se perde em silêncio** | Nenhum item é descartado, nenhum lembrete é omitido e nenhum erro é escondido sem aviso. Entre duplicar e perder um lembrete, **duplica**. |
| **RN-04** | **O usuário tem a palavra final** | Os dados ficam em arquivos legíveis e editáveis pelo usuário. Edições manuais são respeitadas e o agente nunca as sobrescreve às cegas. |
| **RN-05** | **Sem adivinhação ao gravar** | Se o agente não tem certeza do que foi pedido, pergunta antes de gravar, alterar, concluir ou cancelar. |
| **RN-06** | **Sem sobrecarga** | Mensagens curtas e priorizadas. Insistência com teto, para não gerar cegueira de notificação. |
| **RN-07** | **Privacidade** | Um único usuário. Dados financeiros e de saúde são tratados como sensíveis. |
| **RN-08** | **Fuso e idioma fixos** | Todas as datas e horários seguem o fuso `America/Sao_Paulo`. A comunicação é em português do Brasil. |

### 1.2 Glossário

| Termo | Definição |
| :--- | :--- |
| **Usuário** | A única pessoa autorizada a conversar com o agente. |
| **Agente** | O assistente (Life Agent). |
| **Item** | Unidade de agenda. Pode ser **compromisso**, **boleto** ou **tarefa**. |
| **Compromisso** | Evento com data e hora marcadas. |
| **Boleto** | Conta a pagar com data de vencimento. |
| **Tarefa** | Algo a fazer, sem hora marcada (pode ter prazo). |
| **Meta** | Objetivo da semana ou do mês, com prazo e status. |
| **Ocorrência** | Cada repetição de um item recorrente. |
| **Alerta** | Qualquer mensagem proativa enviada pelo agente sobre um item. |
| **Aviso** | Alerta antecipado, enviado antes do horário ou prazo do item. |
| **Cobrança** | Alerta repetido quando o aviso não teve resposta. |
| **Ciência** | O usuário informa que viu o alerta, sem concluir o item. |
| **Conclusão** | O usuário informa que o item foi feito (no caso do boleto, **pago**). |
| **Adiamento** | Novo alerta mais tarde, **sem mudar** a data do item. |
| **Remarcação** | Mudança da data e/ou hora do item. |
| **Crítico** | Item cuja omissão tem custo alto: todo boleto e toda tarefa marcada como crítica pelo usuário. |
| **Atrasado** | Item pendente cujo vencimento ou horário já passou. |
| **Não confirmado** | Item para o qual o agente esgotou as tentativas de alerta sem resposta do usuário. |
| **Janela de silêncio** | Período em que o agente não envia mensagens proativas. |
| **Ritual** | Mensagem proativa fixa: briefing matinal ou check-in noturno. |
| **Recuperação** | Tratamento do que ocorreu durante uma indisponibilidade do agente. |

### 1.3 Convenções

- **ID dos requisitos:** `RF-<MÓDULO>-<nn>`.
- **Prioridade:** **Must** (indispensável), **Should** (importante), **Could** (desejável).
- **Fase:** conforme o roadmap ajustado. **1** = core local, **2** = proatividade e canal, **3** = polimento e produção.
- **Valores marcados como "inicial"** são padrões propostos, a confirmar na Seção 12 (Decisões pendentes).

---

## 2. Acesso (ACE)

#### RF-ACE-01 — Usuário único autorizado
**Prioridade:** Must · **Fase:** 2

O agente atende **exclusivamente** ao usuário autorizado.

**Regras**
- Mensagens de qualquer outro remetente, incluindo grupos, são ignoradas: sem resposta e sem alteração de dados.
- Alertas e rituais são enviados somente ao usuário autorizado.
- Trocar o remetente autorizado é uma configuração feita fora da conversa, nunca por mensagem.

**Aceite**
- Uma mensagem de terceiro não gera resposta nem altera nenhum dado.

---

## 3. Itens: compromissos, boletos e tarefas (ITM)

#### RF-ITM-01 — Tipos de item e atributos
**Prioridade:** Must · **Fase:** 1

Todo item pertence a um dos três tipos abaixo.

| Tipo | Quando usar | Obrigatórios | Opcionais |
| :--- | :--- | :--- | :--- |
| **Compromisso** | Evento com data e hora | título, data, hora (ou "dia inteiro") | local, observação |
| **Boleto** | Conta a pagar | título, data de vencimento | hora-limite, valor, observação |
| **Tarefa** | Algo a fazer sem hora marcada | título | prazo (data e, opcionalmente, hora), marcação de crítica, observação |

**Regras**
- Todo item tem um estado: **pendente**, **concluído** ou **cancelado**.
- **Atrasado** não é um estado gravado: é a condição de um item pendente cujo vencimento ou horário já passou.
- Classificação quando o usuário não diz o tipo: com data e hora marcadas é compromisso; com palavras como "boleto", "conta" ou "pagar" é boleto; nos demais casos é tarefa. O tipo escolhido sempre aparece na confirmação (RF-ITM-04).

---

#### RF-ITM-02 — Criar item por mensagem
**Prioridade:** Must · **Fase:** 1

O usuário cria itens em linguagem natural, por texto ou áudio.

**Regras**
- Expressões relativas ("amanhã", "sexta", "daqui 2 horas") são resolvidas com base na data, na hora e no fuso atuais.
- Expressões vagas de horário ("cedo", "de tarde", "no fim do mês") **não são gravadas**: o agente pergunta o horário ou a data exata.
- Uma mensagem pode criar vários itens. Cada um é confirmado individualmente na mesma resposta.

**Aceite**
- "Dentista sexta às 18h" cria um compromisso na próxima sexta, às 18h.
- "Dentista amanhã cedo" gera uma pergunta sobre o horário, sem gravar nada antes da resposta.

---

#### RF-ITM-03 — Dados mínimos e perguntas de esclarecimento
**Prioridade:** Must · **Fase:** 1

**Regras**
- Se faltar um dado obrigatório (RF-ITM-01), o agente pergunta **somente o que falta**, uma pergunta por vez.
- Se o usuário não responder, **nada é gravado**. O agente menciona a pendência uma única vez no próximo ritual.

---

#### RF-ITM-04 — Confirmação da interpretação
**Prioridade:** Must · **Fase:** 1

Toda criação, remarcação ou alteração é confirmada de volta com o que o agente entendeu.

**Regras**
- A confirmação inclui **tipo, título, dia da semana, data e hora**.
- Exemplo: "Anotado: compromisso 'Dentista', sexta, 11/12, 18h."
- O objetivo é o usuário perceber na hora um erro de interpretação (por exemplo, "sexta" ou "amanhã").

---

#### RF-ITM-05 — Datas no passado e criação tardia
**Prioridade:** Must · **Fase:** 1

**Regras**
- Se a data e hora pedidas já passaram, o agente pergunta se o usuário quis dizer outra data antes de gravar.
- Se o item é criado tão perto do horário que algum aviso previsto já passou, **esse aviso não é enviado retroativamente**. Só os avisos futuros são mantidos.
- Nesse caso, o agente informa o tempo restante na confirmação (ex.: "falta 20 min").

---

#### RF-ITM-06 — Identificador único e estável
**Prioridade:** Must · **Fase:** 1

**Regras**
- Todo item tem um identificador único e permanente, atribuído na criação.
- Itens criados manualmente pelo usuário, sem identificador, recebem um na primeira leitura pelo agente.
- Renomear ou editar um item **não altera** seu identificador.
- Todas as referências ao item usam o identificador: conclusão, adiamento e o controle de quais alertas já foram enviados.
- Identificadores duplicados (por exemplo, uma linha copiada à mão) são **reportados ao usuário** (RF-ITM-14), nunca resolvidos em silêncio.

**Aceite**
- Renomear o título de um item no arquivo não gera alerta duplicado nem reenvia alertas já enviados.

---

#### RF-ITM-07 — Consultar agenda
**Prioridade:** Must · **Fase:** 1

**Regras**
- O usuário consulta por período (hoje, amanhã, semana, datas), por tipo, ou por situação (pendentes, atrasados).
- A resposta é cronológica. Itens de dia inteiro e itens sem hora aparecem em bloco separado.
- O limite de itens exibidos segue o RF-RIT-03.

---

#### RF-ITM-08 — Concluir item
**Prioridade:** Must · **Fase:** 1

**Regras**
- O usuário conclui por referência ao título, por referência ao contexto ("esse", "o último") ou por resposta a um alerta (RF-LEM-03).
- Se a referência corresponder a **mais de um item**, o agente lista os candidatos e pergunta qual. Nunca escolhe sozinho.
- Se não corresponder a nenhum, o agente avisa e sugere itens parecidos.
- Concluir um item **encerra todos os alertas pendentes** dele.
- Concluir um item que já está concluído não gera erro: o agente apenas informa.
- Para boletos, "concluído" significa **pago** e depende apenas da declaração do usuário. O agente não verifica o pagamento.

---

#### RF-ITM-09 — Adiar alerta × remarcar item
**Prioridade:** Must · **Fase:** 1

São duas operações distintas e o agente as diferencia.

| Operação | Efeito | Exemplo |
| :--- | :--- | :--- |
| **Adiar (adiamento)** | Novo alerta mais tarde. A data do item **não muda**. | "me lembra daqui 30 min" |
| **Remarcar** | Muda data e/ou hora do item. Os avisos são recalculados. | "passa o dentista para segunda às 10h" |

**Regras**
- Ambas são confirmadas conforme o RF-ITM-04.
- Se o adiamento pedido cair **depois do vencimento ou horário** do item, o agente avisa e pergunta se o usuário quer remarcar.

---

#### RF-ITM-10 — Editar item
**Prioridade:** Should · **Fase:** 1

**Regras**
- O usuário pode alterar título, data, hora, tipo, valor e marcação de crítico.
- Alertas já enviados do cronograma antigo não se repetem. O novo cronograma passa a valer.
- O identificador não muda (RF-ITM-06).

---

#### RF-ITM-11 — Cancelar item
**Prioridade:** Should · **Fase:** 1

**Regras**
- **Cancelado é diferente de concluído**: o item deixa de aparecer nas listas e de gerar alertas, mas permanece registrado.
- Se a intenção de cancelar for ambígua, o agente pede confirmação antes de agir.
- Nenhum cancelamento apaga dados de forma irrecuperável.

---

#### RF-ITM-12 — Desfazer a última alteração
**Prioridade:** Should · **Fase:** 1

**Regras**
- O usuário pode pedir "desfazer" para reverter a última alteração feita pelo agente.
- O alcance (quantas ações para trás) é definido na Seção 12.
- Se o item foi alterado manualmente pelo usuário depois da ação do agente, o agente **recusa** a reversão e mostra a divergência, em vez de sobrescrever.

---

#### RF-ITM-13 — Edições manuais são respeitadas
**Prioridade:** Must · **Fase:** 1

**Regras**
- O usuário pode criar, editar, concluir ou cancelar itens diretamente no arquivo de agenda.
- O agente considera essas mudanças antes de qualquer alerta ou resposta.
- Mudança de data ou hora feita à mão recalcula os avisos. Mudança só de título não gera novos alertas.
- O agente nunca sobrescreve uma edição manual recente sem confirmar com o usuário.

---

#### RF-ITM-14 — Entradas inválidas são sempre reportadas
**Prioridade:** Must · **Fase:** 1

**Regras**
- Uma linha que o agente não consegue interpretar **nunca é ignorada em silêncio**.
- O aviso é dado no próximo briefing, identificando a linha e o conteúdo (ex.: "linha 14, não entendi: ...").
- O aviso se repete a cada briefing até a linha ser corrigida.
- A regra vale para os arquivos de agenda, metas e perfil.

---

## 4. Lembretes e cobrança (LEM)

#### RF-LEM-01 — Escada de alertas por tipo
**Prioridade:** Must · **Fase:** 2

Os alertas de cada item seguem uma escada fixa definida pelo tipo (valores iniciais, fixos na Fase 2).

| Tipo | Avisos | Cobrança | Depois do horário |
| :--- | :--- | :--- | :--- |
| **Compromisso** | 1 h antes e 15 min antes | Não há | Não cobra. Se não estiver concluído, o check-in pergunta "deu certo?". |
| **Boleto** | Véspera do vencimento e dia do vencimento (antes da hora-limite, se houver) | 1 cobrança, 30 min após o aviso do dia, se não estiver pago | Segue visível como atrasado (RF-LEM-09). |
| **Tarefa crítica** | No prazo (dia e/ou hora) | 1 cobrança, 30 min após o aviso | Fica como "não confirmado" para o briefing. |
| **Tarefa comum** | Sem alerta dedicado | Não há | Aparece só no briefing e no check-in. |

**Regras**
- Item concluído ou cancelado **nunca** gera alertas.
- Etapas cujo momento já passou na criação do item não são enviadas retroativamente (RF-ITM-05).
- Compromisso de **dia inteiro** aparece no briefing do dia, sem aviso dedicado (inicial).

---

#### RF-LEM-02 — Ciência × conclusão
**Prioridade:** Must · **Fase:** 2

O usuário responde a um alerta de três formas distintas.

| Resposta | Efeito |
| :--- | :--- |
| **Concluir** ("feito", "paguei") | Conclui o item e encerra todos os alertas dele. |
| **Ciência** ("vi", "ok", "tô indo") | Encerra a **cobrança desse alerta**, mas o item continua pendente e segue nas listas e no check-in. |
| **Adiar** ("adia 30") | Cria novo alerta mais tarde (RF-LEM-04). |

---

#### RF-LEM-03 — Resposta curta ao último alerta
**Prioridade:** Must · **Fase:** 2

**Regras**
- Respostas curtas sem citar o item ("feito", "ok", "30", "adia 1h") valem para o **último alerta enviado**.
- Se houver mais de um alerta recente sem resposta, o agente pergunta a qual item o usuário se refere.
- Se a resposta chegar muito depois do alerta (inicial: mais de 2 h), o agente confirma o item antes de agir.
- Esta regra entrega o princípio de zero fricção (RN-02) sem depender de botões ou menus.

**Aceite**
- Após o alerta "Pagar Internet", a resposta "feito" conclui esse boleto, sem precisar repetir o nome.

---

#### RF-LEM-04 — Adiamento de alerta
**Prioridade:** Must · **Fase:** 2

**Regras**
- O usuário informa um tempo relativo ("daqui 30 min") ou um horário ("às 15h").
- O novo alerta é enviado no horário pedido.
- Se esse horário cair na janela de silêncio, vale o RF-LEM-06.
- Adiar **não** é ciência: o item continua exigindo atenção.

---

#### RF-LEM-05 — Teto de insistência e "não confirmado"
**Prioridade:** Must · **Fase:** 2

**Regras**
- Cada alerta tem no máximo **2 tentativas** (aviso + 1 cobrança).
- Esgotadas as tentativas sem resposta, o agente **para** de insistir naquele alerta.
- O item continua pendente, é marcado como **não confirmado** e aparece no próximo briefing.
- Não há insistência indefinida, para evitar cegueira de notificação (RN-06).

---

#### RF-LEM-06 — Janela de silêncio
**Prioridade:** Must · **Fase:** 2

**Regras**
- O agente **não envia mensagens proativas** dentro da janela de silêncio definida no perfil.
- Alertas que cairiam dentro da janela são retidos e enviados juntos, de forma consolidada, quando ela termina.
- A única exceção são itens que o usuário marcou explicitamente como "avisar mesmo no silêncio". Essas exceções devem ser raras.
- Se o horário de um item cair dentro da janela, o agente avisa na criação (ex.: "esse horário cai no seu silêncio; quer que eu avise antes de dormir?").
- O silêncio vale **só para mensagens proativas**. Quando o usuário escreve durante a janela, o agente responde normalmente.

---

#### RF-LEM-07 — Sem duplicidade e sem perda
**Prioridade:** Must · **Fase:** 2

**Regras**
- Cada etapa de alerta de cada item é enviada **uma única vez**.
- Reiniciar o agente não reenvia alertas já entregues.
- Se o envio falhar, o alerta continua pendente e é reenviado.
- Quando for impossível saber se um alerta foi entregue, o agente **prefere reenviar** (RN-03). Um duplicado raro é aceitável. Um lembrete perdido, não.

**Aceite**
- Uma falha de envio não faz o alerta ser dado como enviado.
- Um reinício do agente não repete alertas já entregues.

---

#### RF-LEM-08 — Recuperação após indisponibilidade
**Prioridade:** Must · **Fase:** 2

**Regras**
- Quando o agente volta de uma queda, **não envia uma rajada** de alertas atrasados.
- Ele envia **uma única mensagem consolidada** com o que passou durante a indisponibilidade, ordenada por urgência (ex.: "você perdeu estes 3 itens").
- Cada item listado vem com as opções concluir ou remarcar.
- Itens que ainda estão no futuro seguem a escada normal.
- A mensagem consolidada respeita a janela de silêncio (RF-LEM-06).

**Aceite**
- Uma simulação de 2 h de queda com 10 alertas vencidos gera 1 mensagem, não 10.

---

#### RF-LEM-09 — Boleto atrasado permanece visível
**Prioridade:** Must · **Fase:** 2

**Regras**
- Um boleto pendente com vencimento passado é tratado como **atrasado**.
- Ele aparece em **todo briefing e todo check-in** até ser marcado como pago ou cancelado.
- Depois do vencimento, o agente não cria cobranças dedicadas além das previstas na escada (RF-LEM-01). A visibilidade diária nos rituais é o mecanismo de insistência.

---

#### RF-LEM-10 — Adiamentos repetidos
**Prioridade:** Could · **Fase:** 2

**Regras**
- Quando o mesmo item é adiado várias vezes (inicial: 3), o agente pergunta se o usuário prefere remarcar ou cancelar.
- O tom é neutro, sem cobrança moral (RF-CON-01).

---

#### RF-LEM-11 — Parâmetros da escada configuráveis
**Prioridade:** Could · **Fase:** 3

**Regras**
- Intervalos, número de tentativas e avisos por tipo passam a ser editáveis no perfil.
- Valores inválidos voltam ao padrão, com aviso no briefing (RF-PER-03).

---

## 5. Rituais: briefing e check-in (RIT)

#### RF-RIT-01 — Briefing matinal
**Prioridade:** Must · **Fase:** 2

Mensagem enviada no horário configurado (padrão 08:30).

**Conteúdo, nesta ordem**
1. **Compromissos de hoje**, em ordem cronológica.
2. **Boletos** vencendo hoje e amanhã, e boletos **atrasados**.
3. **Tarefas** com prazo hoje, atrasadas e itens **não confirmados** do dia anterior.
4. **Meta principal** (RF-MET-03).
5. **Avisos do sistema**: linhas inválidas (RF-ITM-14), conflitos de sincronização (RF-INT-01) e pendências de esclarecimento (RF-ITM-03).

**Regras**
- Seções vazias são omitidas.
- Se não há nada, o agente envia uma mensagem curta dizendo que o dia está livre.

---

#### RF-RIT-02 — Check-in noturno
**Prioridade:** Must · **Fase:** 2

Mensagem enviada no horário configurado (padrão 21:00).

**Regras**
- Pergunta o que foi fechado no dia e lista os itens pendentes de hoje.
- O usuário pode marcar vários itens em uma só resposta ("fechei 1 e 3").
- Para cada item não fechado, o usuário escolhe: manter pendente, remarcar ou cancelar.
- Sem resposta, o item fica pendente e marcado como **não confirmado** para o briefing seguinte.
- Antecipa o **primeiro compromisso de amanhã** (com horário) e os boletos que vencem amanhã.
- O check-in **não insiste**: é enviado uma vez e, se não houver resposta, o agente não cobra.

---

#### RF-RIT-03 — Mensagens curtas e priorizadas
**Prioridade:** Must · **Fase:** 2

**Regras**
- Mensagens dos rituais e consultas são breves e ordenadas por urgência.
- Cada seção mostra no máximo N itens (inicial: 5). O restante vira "+X outros, quer ver tudo?".
- Cada mensagem pede **uma única ação ou resposta** ao usuário.

---

#### RF-RIT-04 — Ritual perdido por indisponibilidade
**Prioridade:** Should · **Fase:** 2

**Regras**
- Se a hora do briefing passou durante uma indisponibilidade e o agente volta **antes do horário do check-in do mesmo dia**, o briefing é enviado ao retornar, **unificado** com a mensagem de recuperação (RF-LEM-08).
- Um check-in perdido **não** é enviado depois. Os itens pendentes entram no briefing do dia seguinte.

---

#### RF-RIT-05 — Horários dos rituais vêm do perfil
**Prioridade:** Must · **Fase:** 2

**Regras**
- Os horários do briefing e do check-in são os definidos no perfil (padrões 08:30 e 21:00).
- Mudanças feitas no perfil valem a partir do próximo agendamento, sem intervenção técnica.

---

## 6. Metas (MET)

#### RF-MET-01 — Cadastro de metas
**Prioridade:** Should · **Fase:** 2

**Regras**
- Uma meta tem: título, período (semana, mês ou outro), prazo, status, marcação de **principal** e progresso (opcional).
- Pode ser criada por mensagem ou áudio, com a confirmação do RF-ITM-04.

---

#### RF-MET-02 — Atualizar progresso e status
**Prioridade:** Should · **Fase:** 2

**Regras**
- Status possíveis: **ativa**, **concluída** e **abandonada**.
- **Atrasada** é derivado: meta ativa com prazo vencido.
- O usuário atualiza progresso e status por mensagem.

---

#### RF-MET-03 — Meta principal no briefing
**Prioridade:** Should · **Fase:** 2

**Regras**
- O briefing mostra **uma** meta: a marcada como principal.
- Sem meta principal, mostra a meta ativa com o prazo mais próximo.
- Sem metas ativas, a seção é omitida.

---

#### RF-MET-04 — Destaque de prazo próximo
**Prioridade:** Could · **Fase:** 3

**Regras**
- Meta ativa com prazo em até 2 dias (inicial) aparece destacada no briefing.
- Não há alertas dedicados para metas.

---

## 7. Perfil e preferências (PER)

#### RF-PER-01 — Preferências do usuário
**Prioridade:** Must · **Fase:** 1

O perfil guarda as preferências que governam o comportamento do agente.

| Preferência | Uso | Padrão se ausente |
| :--- | :--- | :--- |
| Horário de acordar | Referência de rotina e fim da janela de silêncio | a confirmar |
| Horário de dormir | Referência de rotina e início da janela de silêncio | a confirmar |
| Janela de silêncio (início e fim) | RF-LEM-06 | do horário de dormir ao de acordar |
| Horário do briefing | RF-RIT-01 | 08:30 |
| Horário do check-in | RF-RIT-02 | 21:00 |
| Tom de comunicação | RF-CON-01 | neutro |

---

#### RF-PER-02 — Perfil somente leitura para o agente (MVP)
**Prioridade:** Must · **Fase:** 1

**Regras**
- O agente **não altera** o perfil. Quem edita é o usuário.
- Se o usuário pedir uma mudança de preferência por mensagem, o agente explica que ela deve ser feita no arquivo de perfil.
- Depois do MVP, o agente poderá **propor** a mudança e aplicá-la só com confirmação explícita.
- Motivo: evitar que uma interpretação errada altere em silêncio a janela de silêncio ou os horários dos rituais.

---

#### RF-PER-03 — Perfil ausente ou inválido
**Prioridade:** Must · **Fase:** 1

**Regras**
- Se o perfil não existir, ou se algum campo for inválido, o agente usa os **padrões** e continua funcionando.
- O agente avisa no próximo briefing qual campo foi afetado e que valor passou a valer (RN-03).

---

## 8. Conversação (CON)

#### RF-CON-01 — Idioma e tom
**Prioridade:** Must · **Fase:** 1

**Regras**
- Toda a comunicação é em português do Brasil.
- Mensagens **curtas e diretas**, com **uma pergunta por vez**.
- O tom é neutro e acolhedor, **sem culpabilizar** o usuário por atrasos ou esquecimentos e sem cobranças punitivas.

---

#### RF-CON-02 — Entrada por áudio
**Prioridade:** Should · **Fase:** 2

**Regras**
- Um áudio tem o mesmo efeito que um texto equivalente.
- O agente **devolve o que entendeu** (resumo do que foi dito e o item interpretado) para o usuário checar.
- Se o áudio for ininteligível ou ambíguo, o agente pede para repetir ou enviar por texto. **Nada é gravado** a partir de áudio não compreendido.

---

#### RF-CON-03 — Contexto recente
**Prioridade:** Must · **Fase:** 1

**Regras**
- O agente usa as mensagens recentes para resolver referências como "esse", "adia ele" ou "e amanhã?".
- Se a referência não puder ser resolvida com segurança, o agente pergunta (RN-05).

---

#### RF-CON-04 — Incerteza leva a perguntar, não a agir
**Prioridade:** Must · **Fase:** 1

**Regras**
- O agente **nunca** cria, altera, conclui ou cancela um item com base numa interpretação que ele mesmo considera incerta.
- Mensagens fora do escopo (conversa solta) recebem resposta breve e **não alteram dados**.

---

## 9. Recorrência (REC)

Itens que se repetem: boleto mensal, remédio, academia. A recorrência completa fica para a Fase 3. Enquanto isso, o RF-REC-05 cobre o caso mais comum com um paliativo simples.

#### RF-REC-01 — Itens recorrentes
**Prioridade:** Should · **Fase:** 3

**Regras**
- Um item pode ter regra de repetição: **diária**, **semanal** (dias da semana) ou **mensal** (dia do mês).
- A repetição pode ter data final ou número de ocorrências (opcional).
- Cada **ocorrência** tem estado e alertas próprios.

---

#### RF-REC-02 — Concluir gera a próxima ocorrência
**Prioridade:** Should · **Fase:** 3

**Regras**
- Ao concluir uma ocorrência, a próxima é agendada segundo a regra de repetição.
- Se a próxima já existir, não é criada de novo.

---

#### RF-REC-03 — Exceção em uma única ocorrência
**Prioridade:** Should · **Fase:** 3

**Regras**
- Adiar, remarcar ou cancelar **uma ocorrência** não afeta as demais.
- Ao alterar um item recorrente, o agente pergunta se a mudança vale para **só esta ocorrência** ou para **a série toda**.

---

#### RF-REC-04 — Regras de calendário
**Prioridade:** Should · **Fase:** 3

**Regras**
- Quando o dia do mês não existe (ex.: dia 31 em meses menores), vale a regra definida na Seção 12.
- Dias úteis e feriados **não** fazem parte do escopo inicial.

---

#### RF-REC-05 — Paliativo: perguntar o próximo mês
**Prioridade:** Could · **Fase:** 2

**Regras**
- Ao concluir um boleto, o agente pergunta: "criar o do próximo mês?".
- Se o usuário aceitar, o novo boleto mantém título e valor, com vencimento no mesmo dia do mês seguinte.
- Esta regra deixa de ser necessária quando o RF-REC-01 entrar em operação.

---

## 10. Integridade, continuidade e privacidade (INT)

#### RF-INT-01 — Conflitos de sincronização
**Prioridade:** Must · **Fase:** 2

**Regras**
- O agente detecta cópias conflitantes dos arquivos de agenda, metas ou perfil (por exemplo, quando o usuário e o agente alteraram o mesmo arquivo antes de sincronizar).
- O usuário é avisado no próximo briefing e na próxima confirmação de escrita, com a indicação de qual arquivo está em conflito.
- O agente **não mescla nem apaga** a cópia conflitante por conta própria.
- Enquanto o conflito existir, os alertas continuam funcionando com base no arquivo principal.

---

#### RF-INT-02 — Aviso de indisponibilidade do agente
**Prioridade:** Should · **Fase:** 3

**Regras**
- Se o agente ficar indisponível além de um limite tolerado (Seção 12), o usuário é avisado por um **canal independente** do principal.
- Ao voltar, o agente informa o período em que ficou indisponível, junto com a recuperação (RF-LEM-08).
- Motivo: o canal principal não consegue avisar que ele próprio caiu.

---

#### RF-INT-03 — Preservação dos dados
**Prioridade:** Must · **Fase:** 2

**Regras**
- Os arquivos de agenda, metas e perfil têm **backup periódico**.
- Nenhuma operação do agente destrói dados sem possibilidade de recuperação. Cancelamentos e exclusões preservam o registro (RF-ITM-11).

---

#### RF-INT-04 — Privacidade de dados sensíveis
**Prioridade:** Must · **Fase:** 2

**Regras**
- Dados financeiros (boletos, valores) e de saúde (remédios, consultas) só são enviados aos serviços estritamente necessários ao funcionamento.
- O serviço de IA utilizado deve ter termos que **não permitam o uso desses dados para treinamento**. Planos que o permitam não são usados com dados reais.
- O usuário é informado de quais serviços externos processam seus dados.
- Os dados nunca são expostos a remetentes não autorizados (RF-ACE-01).

---

#### RF-INT-05 — Trilha das operações do agente
**Prioridade:** Should · **Fase:** 1

**Regras**
- Toda alteração feita pelo agente é registrada: o que mudou, quando, o valor anterior e o novo.
- A trilha sustenta o desfazer (RF-ITM-12) e a auditoria do que o agente fez.

---

## 11. Fora de escopo

Itens abaixo **não** fazem parte destes requisitos. Alguns podem ser avaliados no futuro.

- Mais de um usuário ou mais de uma conta.
- Integração com calendários externos (Google Calendar, Outlook).
- Pagamento de boletos ou integração bancária. O agente apenas lembra e registra o que o usuário declara.
- Leitura de boleto por foto ou código de barras.
- Envio de mensagens a terceiros em nome do usuário.
- Análise de hábitos, relatórios de produtividade e gamificação.
- Feriados e dias úteis na recorrência.
- Interface própria (aplicativo ou site). A interação é pela conversa e pelos arquivos do usuário.

---

## 12. Decisões pendentes

Pontos de negócio que precisam ser definidos para fechar os valores "iniciais" acima.

| ID | Decisão | Requisito afetado | Proposta atual |
| :-: | :--- | :--- | :--- |
| **D-01** | "ok" significa **ciência** (vi) ou **conclusão**? | RF-LEM-02 | Ciência. Só "feito/paguei" conclui. |
| **D-02** | Como uma tarefa vira **crítica**? | RF-LEM-01 | Só por marcação explícita do usuário. |
| **D-03** | Horário padrão dos avisos de itens **sem hora** (boleto sem hora-limite, tarefa crítica só com data) | RF-LEM-01 | Definir um horário fixo no perfil. |
| **D-04** | Compromisso cujo horário cai **dentro** da janela de silêncio: avisar antes de dormir ou exigir exceção explícita? | RF-LEM-06 | Perguntar na criação. |
| **D-05** | Boleto atrasado merece **cobrança dedicada diária** além do briefing? | RF-LEM-09 | Não, só visibilidade nos rituais. |
| **D-06** | Como definir a **meta principal**? | RF-MET-03 | Marcada pelo usuário; senão, prazo mais próximo. |
| **D-07** | Limites: itens por seção (N), ações que o desfazer alcança | RF-RIT-03, RF-ITM-12 | N = 5; desfazer da última ação. |
| **D-08** | Recorrência mensal no **dia 31**: último dia do mês ou pular o mês? | RF-REC-04 | Último dia do mês. |
| **D-09** | Tolerância de indisponibilidade antes do aviso externo | RF-INT-02 | A definir (minutos). |
| **D-10** | Opções de **tom** de comunicação | RF-PER-01, RF-CON-01 | Neutro como padrão. |
| **D-11** | Quantos adiamentos antes de intervir; validade da resposta curta ao alerta | RF-LEM-10, RF-LEM-03 | 3 adiamentos; 2 h. |
| **D-12** | Compromisso de **dia inteiro** ganha aviso na véspera? | RF-LEM-01 | Não, só briefing do dia. |
| **D-13** | Horários padrão de **acordar e dormir** quando o perfil não os informa | RF-PER-01 | A definir. |

---

## 13. Resumo por fase

| Fase | Requisitos |
| :--- | :--- |
| **1 — Core local** | RF-ITM-01 a 14, RF-PER-01 a 03, RF-CON-01, 03 e 04, RF-INT-05 |
| **2 — Proatividade e canal** | RF-ACE-01, RF-LEM-01 a 10, RF-RIT-01 a 05, RF-MET-01 a 03, RF-CON-02, RF-REC-05, RF-INT-01, 03 e 04 |
| **3 — Polimento e produção** | RF-LEM-11, RF-MET-04, RF-REC-01 a 04, RF-INT-02 |

### Requisitos que sustentam o diferencial para TDAH

Se o prazo apertar, estes são os que não podem ser cortados:

- **RF-LEM-01, 05 e 06:** escada de alertas com teto e janela de silêncio.
- **RF-LEM-07 e 08:** sem perda, sem duplicidade e recuperação consolidada.
- **RF-LEM-02 e 03:** resposta curta ao último alerta.
- **RF-ITM-04 e RF-CON-04:** confirmação da interpretação e pergunta em caso de dúvida.
- **RF-ITM-14:** nada é ignorado em silêncio.
