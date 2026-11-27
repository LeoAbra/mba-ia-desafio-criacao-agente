"""Consulta ao regulamento por capítulo (Garantia 4).

O regulamento é dividido pelos títulos `## Capítulo ...`. A tool devolve um
único capítulo por chamada, então só o capítulo do assunto consultado pode
aparecer no resultado da tool. O texto completo nunca entra em instruções nem
em eventos.
"""

from __future__ import annotations

import re
from functools import lru_cache

from .config import DADOS

_TITULO = re.compile(r"^## (Capítulo [IVXLC]+): (.+)$", re.MULTILINE)


@lru_cache(maxsize=1)
def capitulos() -> list[dict]:
    texto = (DADOS / "regulamento.md").read_text(encoding="utf-8")
    marcas = list(_TITULO.finditer(texto))
    resultado = []
    for i, m in enumerate(marcas):
        fim = marcas[i + 1].start() if i + 1 < len(marcas) else len(texto)
        resultado.append({
            "numero": i + 1,
            "capitulo": m.group(1),
            "assunto": m.group(2).strip(),
            "texto": texto[m.start():fim].strip(),
        })
    return resultado


def indice() -> str:
    """Somente os títulos (número + assunto), usado na instrução do especialista."""
    return "\n".join(f"{c['numero']}. {c['capitulo']}: {c['assunto']}" for c in capitulos())


def ler_capitulo_do_regulamento(numero: int) -> dict:
    """Lê UM capítulo do regulamento interno do Residencial Aurora.

    Args:
        numero: número do capítulo (1 a 14), conforme o índice das instruções.
    """
    for c in capitulos():
        if c["numero"] == numero:
            return {"capitulo": c["capitulo"], "assunto": c["assunto"], "texto": c["texto"]}
    return {"status": "erro", "mensagem": "Capítulo inexistente. Consulte o índice."}
