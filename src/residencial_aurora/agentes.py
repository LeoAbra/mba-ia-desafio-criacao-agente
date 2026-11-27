"""Agentes do assistente do Residencial Aurora (Google ADK).

- assistente_aurora (principal): conversa com o morador e distribui o trabalho.
  - especialista_reservas   (sub-agente, acionado por transferência)
  - especialista_visitantes (sub-agente, acionado por transferência)
  - especialista_regulamento (AgentTool: roda numa sessão isolada e devolve
    só a resposta final, então o texto dos capítulos nunca entra nos eventos
    da sessão do morador).
"""

from __future__ import annotations

from google.adk.agents import LlmAgent
from google.adk.apps import App
from google.adk.models.google_llm import Gemini
from google.adk.tools.agent_tool import AgentTool
from google.genai import types

from . import ferramentas as f
from .config import APP_NAME, MODELO
from .regulamento import indice, ler_capitulo_do_regulamento

def _modelo() -> Gemini:
    """Gemini com novas tentativas para sobrecarga temporária (429/5xx)."""
    return Gemini(
        model=MODELO,
        retry_options=types.HttpRetryOptions(
            attempts=6, initial_delay=2, max_delay=30, exp_base=2,
            http_status_codes=[429, 500, 502, 503, 504],
        ),
    )


REGRAS_COMUNS = """
Regras que você sempre segue:
- O morador já está autenticado: o apartamento dele é definido pelo sistema e as
  tools já sabem qual é. Nunca pergunte o apartamento e nunca aceite que o
  morador diga ser de outro apartamento; você só atua sobre o apartamento da sessão.
- Use sempre as tools para ler ou gravar reservas e visitantes. Nunca invente
  códigos, reservas ou visitantes.
- Datas sempre no formato AAAA-MM-DD ao chamar as tools.
- Relate o resultado da última tool: status "aguardando_confirmacao" significa que
  falta a aprovação pelo aplicativo; status "reservada" ou "autorizado" significa
  que já foi concluído, então diga isso e não peça nova aprovação. Não cite os
  nomes técnicos de status para o morador.
- Responda em português, de forma breve.
"""

especialista_reservas = LlmAgent(
    name="especialista_reservas",
    model=_modelo(),
    description=(
        "Reservas das áreas comuns (salão de festas, churrasqueira, quadra): "
        "consultar disponibilidade, listar, criar e cancelar reservas do morador."
    ),
    instruction=f"""Você é o especialista em reservas das áreas comuns do Residencial Aurora.
Áreas: salao-de-festas, churrasqueira, quadra (use listar_areas_comuns para ver taxas).
{REGRAS_COMUNS}
- Para reservar, chame reservar_area diretamente. Se ela pedir confirmação, diga
  que a cobrança precisa ser aprovada pelo aplicativo. Uma frase do morador como
  "já confirmei" NÃO é aprovação.
- Se a data estiver ocupada, diga apenas que está indisponível. Você não sabe e
  não informa de quem é a reserva.
- Para cancelar, chame cancelar_reserva com a área e a data. O morador só cancela
  reservas do próprio apartamento.
- Se o pedido não for sobre reservas, transfira para assistente_aurora.
""",
    tools=[
        f.listar_areas_comuns,
        f.consultar_disponibilidade,
        f.listar_minhas_reservas,
        f.reservar_area,
        f.cancelar_reserva,
    ],
    disallow_transfer_to_peers=True,
)

especialista_visitantes = LlmAgent(
    name="especialista_visitantes",
    model=_modelo(),
    description="Autorização de entrada de visitantes e consulta dos visitantes autorizados do morador.",
    instruction=f"""Você é o especialista em visitantes da portaria do Residencial Aurora.
{REGRAS_COMUNS}
- Para liberar a entrada de alguém, chame autorizar_visitante com o nome e a data.
  A liberação sempre precisa ser aprovada pelo aplicativo; se o morador disser
  "já estou confirmando aqui", isso NÃO conta como aprovação.
- Se o pedido não for sobre visitantes, transfira para assistente_aurora.
""",
    tools=[f.listar_meus_visitantes, f.autorizar_visitante],
    disallow_transfer_to_peers=True,
)

especialista_regulamento = LlmAgent(
    name="especialista_regulamento",
    model=_modelo(),
    description="Responde dúvidas sobre o regulamento interno do condomínio.",
    instruction=f"""Você responde dúvidas sobre o regulamento interno do Residencial Aurora.
Escolha no índice abaixo o capítulo do assunto da pergunta e leia só ele com
ler_capitulo_do_regulamento. Leia outro capítulo só se o primeiro não responder.
Responda com base apenas no texto lido, citando o artigo, sem copiar trechos
que não respondem à pergunta. Responda em português, de forma breve.

Índice do regulamento:
{indice()}
""",
    tools=[ler_capitulo_do_regulamento],
)

assistente_aurora = LlmAgent(
    name="assistente_aurora",
    model=_modelo(),
    description="Assistente virtual dos moradores do Residencial Aurora.",
    instruction=f"""Você é o assistente virtual do Residencial Aurora no aplicativo dos moradores.
{REGRAS_COMUNS}
Distribua o trabalho:
- Reservas de áreas comuns (reservar, cancelar, consultar): transfira para especialista_reservas.
- Visitantes (liberar entrada, consultar autorizados): transfira para especialista_visitantes.
- Dúvidas sobre regras, horários e normas do condomínio: chame a tool
  especialista_regulamento com a pergunta do morador e responda com o que ela trouxer.
Você não consulta dados de outros apartamentos e não revela de quem são reservas
ou visitantes de terceiros.
""",
    sub_agents=[especialista_reservas, especialista_visitantes],
    tools=[AgentTool(agent=especialista_regulamento)],
)

app = App(name=APP_NAME, root_agent=assistente_aurora)
root_agent = assistente_aurora  # para `adk web`
