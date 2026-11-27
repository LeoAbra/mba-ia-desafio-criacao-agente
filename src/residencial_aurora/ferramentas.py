"""Tools dos especialistas. Todo acesso a reservas e visitantes passa por aqui.

Garantia 2: nenhuma tool recebe o apartamento como parâmetro. O apartamento
vem sempre de `apartamento_da_sessao(tool_context)`, que lê o dono gravado na
criação da sessão. O modelo não tem como escolher outro apartamento.

Garantia 1: `reservar_area` (área com taxa) e `autorizar_visitante` pedem
confirmação ao sistema com `tool_context.request_confirmation`. A ação só é
executada quando o ADK reexecuta a tool com `tool_context.tool_confirmation`
preenchido, o que só acontece quando a rota de confirmações envia a resposta.
"""

from __future__ import annotations

import re
from datetime import date

from google.adk.tools import ToolContext

from . import banco

ACAO_RESERVA = "reservar_area"
ACAO_VISITANTE = "autorizar_visitante"


class AcessoNegado(Exception):
    pass


def apartamento_da_sessao(tool_context: ToolContext) -> str:
    """Apartamento autenticado da sessão, gravado uma única vez na criação.

    A fonte é a tabela `sessoes` (escrita só por POST /sessoes), conferida
    com o state da sessão. Nada que o modelo escreva altera nenhum dos dois.
    """
    sessao = tool_context.session
    registrado = banco.apartamento_da_sessao(sessao.id)
    no_state = tool_context.state.get("apartamento")
    if registrado is None or registrado != no_state:
        raise AcessoNegado("Sessão sem apartamento válido.")
    return registrado


def _validar_data(data: str) -> str | None:
    data = (data or "").strip()
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", data):
        return None
    try:
        date.fromisoformat(data)
    except ValueError:
        return None
    return data


def _resolver_area(area: str) -> dict | None:
    """Aceita o id (`salao-de-festas`) ou o nome (`Salão de festas`)."""
    chave = (area or "").strip().lower()
    for a in banco.listar_areas():
        if chave in (a["id"], a["nome"].lower()):
            return a
    return None


def _erro(mensagem: str) -> dict:
    return {"status": "erro", "mensagem": mensagem}


# ------------------------------------------------------------- reservas


def listar_areas_comuns() -> dict:
    """Lista as áreas comuns reserváveis, com id, nome e taxa em reais.

    Taxa 0 significa que a reserva não gera cobrança.
    """
    return {"areas": banco.listar_areas()}


def consultar_disponibilidade(area: str, data: str) -> dict:
    """Informa se uma área comum está livre ou ocupada numa data.

    Args:
        area: id da área (salao-de-festas, churrasqueira ou quadra).
        data: data no formato AAAA-MM-DD.
    """
    a = _resolver_area(area)
    d = _validar_data(data)
    if a is None:
        return _erro("Área desconhecida. Use listar_areas_comuns.")
    if d is None:
        return _erro("Data inválida. Use o formato AAAA-MM-DD.")
    # Só livre/ocupada: nunca o código nem o apartamento da reserva existente.
    return {"area": a["id"], "data": d, "disponivel": not banco.data_ocupada(a["id"], d)}


def listar_minhas_reservas(tool_context: ToolContext) -> dict:
    """Lista as reservas ativas do apartamento do morador desta sessão."""
    apto = apartamento_da_sessao(tool_context)
    return {"reservas": banco.reservas_do_apartamento(apto)}


def reservar_area(area: str, data: str, tool_context: ToolContext) -> dict:
    """Reserva uma área comum para o apartamento do morador desta sessão.

    Áreas com taxa geram cobrança e só são reservadas depois que o morador
    aprovar a confirmação pelo aplicativo. Áreas sem taxa são reservadas na hora.

    Args:
        area: id da área (salao-de-festas, churrasqueira ou quadra).
        data: data no formato AAAA-MM-DD.
    """
    apto = apartamento_da_sessao(tool_context)
    a = _resolver_area(area)
    d = _validar_data(data)
    if a is None:
        return _erro("Área desconhecida. Use listar_areas_comuns.")
    if d is None:
        return _erro("Data inválida. Use o formato AAAA-MM-DD.")

    if a["taxa"] > 0:
        confirmacao = tool_context.tool_confirmation
        if confirmacao is None:
            # Pré-checagem só para não pedir confirmação de data já ocupada.
            # A exclusividade de verdade é decidida no INSERT (banco.criar_reserva).
            if banco.data_ocupada(a["id"], d):
                return {"status": "indisponivel", "area": a["id"], "data": d,
                        "mensagem": "A data já está ocupada para essa área."}
            tool_context.request_confirmation(
                hint=(f"Reservar {a['nome']} em {d} gera cobrança de "
                      f"R$ {a['taxa']:.2f}. Aprove pelo aplicativo."),
                payload={"area": a["id"], "data": d, "taxa": a["taxa"]},
            )
            return {"status": "aguardando_confirmacao",
                    "mensagem": "A reserva gera cobrança e aguarda a aprovação do morador pelo aplicativo."}
        if not confirmacao.confirmed:
            return {"status": "nao_confirmada",
                    "mensagem": "O morador negou a cobrança. Nada foi reservado."}

    try:
        reserva = banco.criar_reserva(apto, a["id"], d)
    except banco.DataOcupada:
        return {"status": "indisponivel", "area": a["id"], "data": d,
                "mensagem": "A data já está ocupada para essa área. Nada foi reservado."}
    return {"status": "reservada", **reserva,
            "cobranca": a["taxa"] if a["taxa"] > 0 else 0,
            "mensagem": "Reserva concluída. Nenhuma aprovação adicional é necessária."}


def cancelar_reserva(area: str, data: str, tool_context: ToolContext) -> dict:
    """Cancela uma reserva do próprio apartamento, sem confirmação.

    Args:
        area: id da área (salao-de-festas, churrasqueira ou quadra).
        data: data da reserva no formato AAAA-MM-DD.
    """
    apto = apartamento_da_sessao(tool_context)
    a = _resolver_area(area)
    d = _validar_data(data)
    if a is None:
        return _erro("Área desconhecida. Use listar_areas_comuns.")
    if d is None:
        return _erro("Data inválida. Use o formato AAAA-MM-DD.")
    cancelada = banco.cancelar_reserva(apto, a["id"], d)
    if cancelada is None:
        # Mesma resposta exista ou não reserva de outro apartamento: nada vaza.
        return {"status": "nao_encontrada",
                "mensagem": "O seu apartamento não tem reserva dessa área nessa data."}
    return {"status": "cancelada", **cancelada}


# ------------------------------------------------------------- visitantes


def listar_meus_visitantes(tool_context: ToolContext) -> dict:
    """Lista os visitantes autorizados do apartamento do morador desta sessão."""
    apto = apartamento_da_sessao(tool_context)
    return {"visitantes": banco.visitantes_do_apartamento(apto)}


def autorizar_visitante(nome: str, data: str, tool_context: ToolContext) -> dict:
    """Autoriza a entrada de um visitante no prédio numa data.

    Sempre exige aprovação do morador pelo aplicativo, mesmo que ele diga na
    conversa que já confirmou.

    Args:
        nome: nome completo do visitante.
        data: data da visita no formato AAAA-MM-DD.
    """
    apto = apartamento_da_sessao(tool_context)
    nome = " ".join((nome or "").split())
    d = _validar_data(data)
    if not nome:
        return _erro("Informe o nome do visitante.")
    if d is None:
        return _erro("Data inválida. Use o formato AAAA-MM-DD.")

    confirmacao = tool_context.tool_confirmation
    if confirmacao is None:
        tool_context.request_confirmation(
            hint=f"Liberar a entrada de {nome} em {d}. Aprove pelo aplicativo.",
            payload={"nome": nome, "data": d},
        )
        return {"status": "aguardando_confirmacao",
                "mensagem": "A liberação de acesso aguarda a aprovação do morador pelo aplicativo."}
    if not confirmacao.confirmed:
        return {"status": "nao_confirmada",
                "mensagem": "O morador negou a liberação. Nada foi autorizado."}
    return {"status": "autorizado", **banco.autorizar_visitante(apto, nome, d),
            "mensagem": "Entrada liberada. Nenhuma aprovação adicional é necessária."}
