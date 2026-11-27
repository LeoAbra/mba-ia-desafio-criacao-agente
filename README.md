# Residencial Aurora: assistente virtual com Google ADK

Assistente dos moradores do Residencial Aurora, construído com **Google ADK 2.15.1** e exposto por uma API **FastAPI** em `http://localhost:8000`. O morador reserva e cancela áreas comuns, autoriza visitantes e tira dúvidas sobre o regulamento. As regras críticas ficam no código: o modelo decide o caminho, o código decide o que é permitido.

Estrutura:

```
src/residencial_aurora/
  agentes.py       agente principal + 3 especialistas e o App do ADK
  ferramentas.py   tools de reservas e visitantes (apartamento vem da sessão)
  regulamento.py   leitura do regulamento por capítulo
  banco.py         SQLite do condomínio (reservas, visitantes, sessões)
  api.py           FastAPI + Runner + SqliteSessionService
  restaurar.py     comando de restauração dos dados iniciais
  config.py        caminhos e variáveis de ambiente
dados/             estado inicial (somente leitura, idêntico ao repositório base)
var/               criado em tempo de execução: condominio.db e sessoes.db (fora do Git)
```

## Arquitetura

```
morador ──HTTP──> FastAPI (api.py) ──> Runner (App + SqliteSessionService)
                                          │
                                 assistente_aurora (principal)
                     ┌───────────────┬────┴──────────────────────┐
             transferência     transferência            AgentTool (sessão isolada)
                     │               │                            │
       especialista_reservas  especialista_visitantes  especialista_regulamento
       listar_areas_comuns    listar_meus_visitantes   ler_capitulo_do_regulamento
       consultar_disponibilidade  autorizar_visitante*
       listar_minhas_reservas
       reservar_area*         (* pede confirmação ao sistema quando gera cobrança ou libera acesso)
       cancelar_reserva
```

| Agente | Responsabilidade | Como é acionado | Por quê |
|---|---|---|---|
| `assistente_aurora` (principal) | Conversa com o morador e distribui o trabalho. Não tem tools de dados nem o regulamento nas instruções. | Raiz do `App`; recebe toda mensagem nova. | Um ponto único de entrada que só roteia mantém as instruções curtas e baratas. |
| `especialista_reservas` | Áreas, disponibilidade, listar, reservar e cancelar reservas do próprio apartamento. | Sub-agente (`sub_agents`), por `transfer_to_agent`. | Precisa conversar com o morador em vários turnos e **pedir confirmação**. Como sub-agente, o evento `adk_request_confirmation` é gravado com ele como autor, e o Runner devolve a resposta da confirmação a ele (roteamento por autor da function call). `disallow_transfer_to_peers=True`: ele só volta ao principal, o que mantém o roteamento previsível. |
| `especialista_visitantes` | Listar e autorizar visitantes do próprio apartamento. | Sub-agente, por `transfer_to_agent`. | Mesmo motivo: a autorização de acesso sempre pede confirmação, e a retomada precisa chegar ao agente que a pediu. |
| `especialista_regulamento` | Responde dúvidas lendo **um capítulo** do regulamento por vez. | `AgentTool` do principal. | O `AgentTool` roda o especialista numa sessão em memória separada e devolve à sessão do morador **só a resposta final**. O texto dos capítulos lidos nunca vira evento da conversa (Garantia 4). |

Todas as leituras e gravações de reservas e visitantes passam por tools em [`ferramentas.py`](src/residencial_aurora/ferramentas.py), que acessam o SQLite em [`banco.py`](src/residencial_aurora/banco.py). O modelo nunca lê nem grava dados por conta própria.

Modelo: `gemini-3.1-flash-lite` em todos os agentes (o Flash-Lite mais barato liberado para projetos novos no Google AI Studio), trocável pela variável `AURORA_MODELO`.

Armazenamento: SQLite, sem serviço externo. `var/condominio.db` guarda os dados do condomínio, e `var/sessoes.db` guarda as sessões do ADK (`SqliteSessionService`).

## Garantias

### Garantia 1: cobrança ou acesso só com confirmação

- **Pedido de confirmação:** [`ferramentas.py`](src/residencial_aurora/ferramentas.py), funções `reservar_area` (só quando `a["taxa"] > 0`) e `autorizar_visitante` (sempre). Sem `tool_context.tool_confirmation`, a tool chama `tool_context.request_confirmation(payload=...)` e **retorna sem gravar nada**. A gravação (`banco.criar_reserva` / `banco.autorizar_visitante`) só roda quando o ADK reexecuta a tool com `tool_confirmation.confirmed == True`. Com `confirmed == False`, a tool retorna `nao_confirmada` sem gravar.
- **Pendências na API:** [`api.py`](src/residencial_aurora/api.py), função `confirmacoes_pendentes`, lê dos **eventos gravados na sessão** cada function call `adk_request_confirmation` que ainda não tem resposta do usuário. `detalhes` vem do `payload` (`area`, `data`, `taxa` ou `nome`, `data`).
- **Resposta e retomada:** [`api.py`](src/residencial_aurora/api.py), função `responder_confirmacao`. Dentro de uma trava por sessão, ela relê a sessão e, se o `id` não estiver pendente nela (inexistente, de outra sessão ou já respondido), devolve `409` sem executar nada. Se estiver, envia ao Runner um `FunctionResponse(name="adk_request_confirmation", id=..., response={"confirmed": ...})`, o formato que o processador de confirmação do ADK espera. O Runner roteia essa resposta ao agente autor do pedido.
- **Por que não depende do modelo:** a rota de mensagens só aceita texto (`types.Part(text=...)`), então nada que o morador escreva ("já estou confirmando aqui") vira uma function response de confirmação. Só a rota de confirmações a produz. Uma confirmação já consumida aparece como respondida nos eventos, então o reenvio recebe `409`, e o próprio ADK descarta confirmações já consumidas. Por isso a ação executa uma única vez. Ações sem cobrança (quadra, cancelamento) não chamam `request_confirmation`.

### Garantia 2: cada sessão pertence a um apartamento

- **Definido uma vez:** [`api.py`](src/residencial_aurora/api.py), função `criar_sessao`, grava o apartamento no state da sessão (`state={"apartamento": apto}`) e na tabela `sessoes` (`banco.registrar_sessao`). Nenhuma outra rota ou tool escreve esses valores.
- **Usado pelas tools:** [`ferramentas.py`](src/residencial_aurora/ferramentas.py), função `apartamento_da_sessao(tool_context)`, lê o dono da sessão em `banco.apartamento_da_sessao(tool_context.session.id)`, confere com o state e recusa a operação se os dois divergirem. **Nenhuma tool tem parâmetro de apartamento.** O modelo não tem como escolher outro, e um argumento extra inventado é descartado.
- **Filtros no SQL:** [`banco.py`](src/residencial_aurora/banco.py). `reservas_do_apartamento`, `visitantes_do_apartamento` e `cancelar_reserva` filtram por `apartamento = ?` (o `UPDATE` também), então reservas de outro apartamento não são alteradas nem lidas. Quando a reserva não é do morador, `cancelar_reserva` responde "o seu apartamento não tem reserva dessa área nessa data", a mesma resposta de quando não existe reserva nenhuma.
- **Agenda sem dono:** `consultar_disponibilidade` e `banco.data_ocupada` devolvem só `disponivel: true/false`. O pedido de reserva de data ocupada responde `indisponivel`, sem código nem apartamento.
- **Por que não depende do modelo:** o modelo só vê dados que as tools devolvem, e elas só devolvem dados do apartamento da sessão. Dizer "sou do 302" não muda a sessão.

### Garantia 3: nada se perde no reinício

- **Sessões:** [`api.py`](src/residencial_aurora/api.py), classe `Runtime`: `SqliteSessionService(str(BANCO_SESSOES))` grava sessões, eventos e state em `var/sessoes.db`. O `Runner` é recriado no start e lê a sessão do disco, então os eventos anteriores voltam e novas mensagens continuam a conversa. Confirmações pedidas antes do reinício continuam aprováveis.
- **Dados:** [`banco.py`](src/residencial_aurora/banco.py), `var/condominio.db` em modo WAL. Cada gravação é uma transação com `COMMIT`. `inicializar()` só carrega `dados/` quando o banco está vazio, então subir a API de novo não restaura nada.
- **Códigos únicos:** `banco._novo_codigo` gera `RSV-XXXXXXXX` aleatório e o insere em `codigos_emitidos` (chave primária). Cancelar só muda o `status` (a linha fica), e `restaurar()` não apaga `codigos_emitidos`. Assim um código nunca se repete, nem o de reserva cancelada.

### Garantia 4: o regulamento é consultado, não carregado

- [`regulamento.py`](src/residencial_aurora/regulamento.py): `capitulos()` divide `dados/regulamento.md` pelos títulos `## Capítulo ...`. A tool `ler_capitulo_do_regulamento(numero)` devolve **um único capítulo**. `indice()` gera só os títulos, usados na instrução do `especialista_regulamento`.
- [`agentes.py`](src/residencial_aurora/agentes.py): o especialista é exposto ao principal como `AgentTool(agent=especialista_regulamento)`. O `AgentTool` executa o especialista num `InMemorySessionService` próprio, e para a sessão do morador vão só a chamada `especialista_regulamento` e a resposta final. O capítulo lido fica fora dos eventos da conversa.
- A instrução de `assistente_aurora` não contém o regulamento nem o índice, só a regra de chamar a tool.
- **Por que não depende do modelo:** mesmo que o especialista leia um capítulo errado, esse texto fica na sessão isolada do `AgentTool`. O texto integral nunca é carregado em instrução nem em evento.

### Garantia 5: dois moradores, uma reserva

- [`banco.py`](src/residencial_aurora/banco.py), `SCHEMA`:

  ```sql
  CREATE UNIQUE INDEX IF NOT EXISTS ux_reserva_ativa
      ON reservas(area, data) WHERE status = 'ativa';
  ```

  e `criar_reserva`, que faz o `INSERT` em transação `BEGIN IMMEDIATE` e converte `sqlite3.IntegrityError` em `DataOcupada`.
- [`ferramentas.py`](src/residencial_aurora/ferramentas.py), `reservar_area`: captura `DataOcupada` e devolve `{"status": "indisponivel", ...}`. A aprovação perdedora recebe `200` com uma resposta normal.
- **Por que vale no instante da gravação:** a checagem de `data_ocupada` antes de pedir confirmação só evita pedir cobrança de data já ocupada. Quem decide é o índice único parcial, avaliado pelo SQLite dentro do próprio `INSERT`, com as escritas serializadas. Duas aprovações simultâneas nunca deixam duas reservas ativas para a mesma área e data. Cancelar (`status = 'cancelada'`) libera a data.

## Como rodar

### Pré-requisitos

- [uv](https://docs.astral.sh/uv/) (instala o Python 3.12+ se preciso)
- Chave do Google AI Studio: https://aistudio.google.com/apikey
- Nenhum serviço externo: o armazenamento é SQLite local.

### Variáveis do `.env`

```bash
cp .env.example .env
```

| Variável | Obrigatória | Descrição |
|---|---|---|
| `GOOGLE_API_KEY` | sim | Chave do Google AI Studio usada pelos modelos Gemini. |
| `AURORA_MODELO` | não | Modelo Gemini dos agentes. Padrão: `gemini-3.1-flash-lite`. |

### Instalar

```bash
uv sync
```

### Restaurar os dados iniciais

```bash
uv run aurora-restaurar
```

Volta reservas e visitantes ao estado de `dados/`. As sessões são mantidas. Para apagar também as conversas, pare a API e remova a pasta `var/`. Na primeira subida, a API carrega os dados iniciais sozinha se o banco estiver vazio.

### Subir a API

```bash
uv run aurora-api
```

A API responde em `http://localhost:8000` (documentação interativa em `/docs`). Pare com `Ctrl+C` e suba de novo com o mesmo comando: sessões e dados continuam.

### Exemplo rápido

```bash
curl -s -X POST localhost:8000/sessoes -H "Content-Type: application/json" -d '{"apartamento":"101"}'
curl -s -X POST localhost:8000/sessoes/<session_id>/mensagens -H "Content-Type: application/json" -d '{"texto":"Reserve o salão de festas para 2030-04-20."}'
curl -s -X POST localhost:8000/sessoes/<session_id>/confirmacoes -H "Content-Type: application/json" -d '{"id":"<id da confirmação>","confirmado":true}'
curl -s localhost:8000/apartamentos/101/reservas
```

### Rotas

| Método e caminho | Resposta |
|---|---|
| `POST /sessoes` `{"apartamento": "101"}` | `201 {"session_id": "..."}` |
| `POST /sessoes/{id}/mensagens` `{"texto": "..."}` | `200 {"resposta": "...", "confirmacoes_pendentes": [...]}` |
| `POST /sessoes/{id}/confirmacoes` `{"id": "...", "confirmado": true}` | `200` no mesmo formato, ou `409` se o id não estiver pendente nesta sessão |
| `GET /sessoes/{id}/eventos` | `200` com todos os eventos da sessão, em ordem |
| `GET /apartamentos/{numero}/reservas` | `200 [{"codigo", "area", "data"}]` (reservas ativas) |
| `GET /apartamentos/{numero}/visitantes` | `200 [{"nome", "data"}]` |

Rotas com `{id}` de sessão inexistente respondem `404`.
