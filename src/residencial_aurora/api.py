"""API HTTP do assistente do Residencial Aurora (FastAPI + Runner do ADK)."""

from __future__ import annotations

import asyncio
import logging
import os
from collections import defaultdict
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.responses import JSONResponse
from google.adk.runners import Runner
from google.adk.sessions.sqlite_session_service import SqliteSessionService
from google.genai import types
from pydantic import BaseModel, Field

from . import banco
from .config import APP_NAME, BANCO_SESSOES, VAR

log = logging.getLogger("aurora")

CONFIRMACAO = "adk_request_confirmation"  # nome da function call de confirmação do ADK


# ------------------------------------------------------------------ modelos


class NovaSessao(BaseModel):
    apartamento: str = Field(min_length=1)


class Mensagem(BaseModel):
    texto: str


class RespostaConfirmacao(BaseModel):
    id: str
    confirmado: bool


# ------------------------------------------------------------------ runtime


class Runtime:
    """Runner + serviço de sessão persistente (Garantia 3)."""

    def __init__(self) -> None:
        from .agentes import app  # import tardio: permite trocar o modelo em testes

        VAR.mkdir(parents=True, exist_ok=True)
        self.sessoes = SqliteSessionService(str(BANCO_SESSOES))
        self.runner = Runner(app=app, session_service=self.sessoes)
        # Uma execução por vez em cada sessão (mensagens e confirmações).
        self.travas: defaultdict[str, asyncio.Lock] = defaultdict(asyncio.Lock)

    async def obter_sessao(self, session_id: str):
        apto = banco.apartamento_da_sessao(session_id)
        if apto is None:
            raise HTTPException(status_code=404, detail="Sessão não encontrada.")
        sessao = await self.sessoes.get_session(
            app_name=APP_NAME, user_id=apto, session_id=session_id
        )
        if sessao is None:
            raise HTTPException(status_code=404, detail="Sessão não encontrada.")
        return sessao


rt: Runtime | None = None


@asynccontextmanager
async def lifespan(_: FastAPI):
    global rt
    banco.inicializar()
    rt = Runtime()
    yield


api = FastAPI(title="Assistente do Residencial Aurora", lifespan=lifespan)


# ------------------------------------------------------- confirmações (G1)


def confirmacoes_pendentes(eventos) -> list[dict]:
    """Confirmações pedidas pelo ADK e ainda não respondidas pelo usuário.

    Lidas direto dos eventos gravados na sessão: o pedido é uma function call
    `adk_request_confirmation`; a resposta é uma function response do usuário
    com o mesmo id, que só a rota de confirmações produz.
    """
    pedidas: dict[str, dict] = {}
    respondidas: set[str] = set()
    for ev in eventos:
        for fc in ev.get_function_calls():
            if fc.name == CONFIRMACAO and fc.id:
                pedidas[fc.id] = fc.args or {}
        if ev.author == "user":
            for fr in ev.get_function_responses():
                if fr.name == CONFIRMACAO and fr.id:
                    respondidas.add(fr.id)
    pendentes = []
    for cid, args in pedidas.items():
        if cid in respondidas:
            continue
        original = args.get("originalFunctionCall") or {}
        conf = args.get("toolConfirmation") or {}
        detalhes = conf.get("payload") or original.get("args") or {}
        pendentes.append({
            "id": cid,
            "acao": original.get("name", ""),
            "detalhes": detalhes,
        })
    return pendentes


def _texto(evento) -> str:
    if evento.author == "user" or not evento.content or evento.partial:
        return ""
    return "".join(
        p.text for p in (evento.content.parts or []) if p.text and not p.thought
    )


async def _executar(session_id: str, apto: str, mensagem: types.Content) -> dict:
    textos: list[str] = []
    try:
        async for evento in rt.runner.run_async(
            user_id=apto, session_id=session_id, new_message=mensagem
        ):
            if t := _texto(evento):
                textos.append(t)
    except Exception:
        # Falha do modelo (ex.: Gemini sobrecarregado mesmo após as novas
        # tentativas). Nenhuma regra depende disso: o que já foi gravado foi
        # gravado pelas tools, e pendências continuam pendentes.
        log.exception("Falha ao executar o agente na sessão %s", session_id)
        raise HTTPException(
            status_code=503,
            detail="O assistente está temporariamente indisponível. Tente novamente.",
        )
    sessao = await rt.obter_sessao(session_id)
    return {
        "resposta": "\n".join(textos).strip(),
        "confirmacoes_pendentes": confirmacoes_pendentes(sessao.events),
    }


# ------------------------------------------------------------------ rotas


@api.post("/sessoes", status_code=201)
async def criar_sessao(corpo: NovaSessao) -> dict:
    apto = corpo.apartamento.strip()
    # Garantia 2: o apartamento é gravado uma única vez, aqui, e é a única
    # fonte que as tools usam (state da sessão + tabela `sessoes`).
    sessao = await rt.sessoes.create_session(
        app_name=APP_NAME, user_id=apto, state={"apartamento": apto}
    )
    banco.registrar_sessao(sessao.id, apto)
    return {"session_id": sessao.id}


@api.post("/sessoes/{session_id}/mensagens")
async def enviar_mensagem(session_id: str, corpo: Mensagem) -> dict:
    sessao = await rt.obter_sessao(session_id)
    async with rt.travas[session_id]:
        conteudo = types.Content(role="user", parts=[types.Part(text=corpo.texto)])
        return await _executar(session_id, sessao.user_id, conteudo)


@api.post("/sessoes/{session_id}/confirmacoes")
async def responder_confirmacao(session_id: str, corpo: RespostaConfirmacao):
    sessao = await rt.obter_sessao(session_id)
    async with rt.travas[session_id]:
        # Relê a sessão dentro da trava: um reenvio sequencial do mesmo id já
        # encontra a resposta anterior gravada e recebe 409.
        sessao = await rt.obter_sessao(session_id)
        pendentes = {p["id"] for p in confirmacoes_pendentes(sessao.events)}
        if corpo.id not in pendentes:
            return JSONResponse(
                status_code=409,
                content={"detail": "Não existe confirmação pendente com esse id nesta sessão."},
            )
        # Resposta no formato que o ADK espera para retomar a tool pausada:
        # function response `adk_request_confirmation` com o id do pedido.
        resposta = types.Content(
            role="user",
            parts=[types.Part(function_response=types.FunctionResponse(
                id=corpo.id,
                name=CONFIRMACAO,
                response={"confirmed": corpo.confirmado},
            ))],
        )
        return await _executar(session_id, sessao.user_id, resposta)


@api.get("/sessoes/{session_id}/eventos")
async def listar_eventos(session_id: str) -> list[dict[str, Any]]:
    sessao = await rt.obter_sessao(session_id)
    return [ev.model_dump(mode="json", exclude_none=True) for ev in sessao.events]


@api.get("/apartamentos/{numero}/reservas")
async def reservas_do_apartamento(numero: str) -> list[dict]:
    return banco.reservas_do_apartamento(numero)


@api.get("/apartamentos/{numero}/visitantes")
async def visitantes_do_apartamento(numero: str) -> list[dict]:
    return banco.visitantes_do_apartamento(numero)


def main() -> None:
    import uvicorn

    logging.basicConfig(level=logging.INFO)
    uvicorn.run(
        api,
        host=os.getenv("AURORA_HOST", "0.0.0.0"),
        port=int(os.getenv("AURORA_PORTA", "8000")),
    )
