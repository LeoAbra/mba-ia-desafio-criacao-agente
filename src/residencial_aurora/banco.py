"""Armazenamento do condomínio em SQLite.

Reservas e visitantes ficam em `var/condominio.db`. Os arquivos de `dados/`
são apenas o estado inicial e nunca são alterados.

Exclusividade (Garantia 5): o índice único parcial `ux_reserva_ativa` impede,
no próprio INSERT, duas reservas ativas para a mesma área na mesma data.
Não importa quantas requisições cheguem ao mesmo tempo: o SQLite serializa as
escritas e a segunda gravação falha com IntegrityError.
"""

from __future__ import annotations

import json
import secrets
import sqlite3
from contextlib import contextmanager
from typing import Iterator

from .config import BANCO_CONDOMINIO, DADOS, VAR

SCHEMA = """
CREATE TABLE IF NOT EXISTS apartamentos (
    numero  TEXT PRIMARY KEY,
    morador TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS areas (
    id   TEXT PRIMARY KEY,
    nome TEXT NOT NULL,
    taxa REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS reservas (
    codigo      TEXT PRIMARY KEY,
    apartamento TEXT NOT NULL,
    area        TEXT NOT NULL REFERENCES areas(id),
    data        TEXT NOT NULL,
    status      TEXT NOT NULL DEFAULT 'ativa' CHECK (status IN ('ativa', 'cancelada'))
);
-- Garantia 5: no máximo UMA reserva ativa por área e data, garantida na gravação.
CREATE UNIQUE INDEX IF NOT EXISTS ux_reserva_ativa
    ON reservas(area, data) WHERE status = 'ativa';
CREATE TABLE IF NOT EXISTS visitantes (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    apartamento TEXT NOT NULL,
    nome        TEXT NOT NULL,
    data        TEXT NOT NULL
);
-- Todo código de reserva já emitido. Não é apagado pela restauração, então um
-- código novo nunca repete o de outra reserva, nem de uma cancelada.
CREATE TABLE IF NOT EXISTS codigos_emitidos (
    codigo TEXT PRIMARY KEY
);
-- Dono de cada sessão: o apartamento é gravado uma única vez, na criação.
CREATE TABLE IF NOT EXISTS sessoes (
    session_id  TEXT PRIMARY KEY,
    apartamento TEXT NOT NULL
);
"""


class DataOcupada(Exception):
    """A área já tem reserva ativa nessa data."""


@contextmanager
def conectar() -> Iterator[sqlite3.Connection]:
    VAR.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(BANCO_CONDOMINIO, timeout=30, isolation_level=None)
    con.row_factory = sqlite3.Row
    try:
        con.execute("PRAGMA journal_mode=WAL")
        con.execute("PRAGMA busy_timeout=30000")
        con.execute("PRAGMA foreign_keys=ON")
        yield con
    finally:
        con.close()


def _ler_json(nome: str) -> list[dict]:
    return json.loads((DADOS / nome).read_text(encoding="utf-8"))


def inicializar() -> None:
    """Cria o schema e, se o banco estiver vazio, carrega os dados iniciais."""
    with conectar() as con:
        con.executescript(SCHEMA)
        vazio = con.execute("SELECT COUNT(*) FROM areas").fetchone()[0] == 0
    if vazio:
        restaurar()


def restaurar() -> None:
    """Volta reservas e visitantes ao estado dos arquivos de `dados/`."""
    with conectar() as con:
        con.executescript(SCHEMA)
        con.execute("BEGIN IMMEDIATE")
        try:
            for tabela in ("reservas", "visitantes", "areas", "apartamentos"):
                con.execute(f"DELETE FROM {tabela}")
            con.executemany(
                "INSERT INTO apartamentos (numero, morador) VALUES (:numero, :morador)",
                _ler_json("apartamentos.json"),
            )
            con.executemany(
                "INSERT INTO areas (id, nome, taxa) VALUES (:id, :nome, :taxa)",
                _ler_json("areas.json"),
            )
            reservas = _ler_json("reservas.json")
            con.executemany(
                "INSERT INTO reservas (codigo, apartamento, area, data) "
                "VALUES (:codigo, :apartamento, :area, :data)",
                reservas,
            )
            con.executemany(
                "INSERT OR IGNORE INTO codigos_emitidos (codigo) VALUES (:codigo)",
                reservas,
            )
            con.executemany(
                "INSERT INTO visitantes (apartamento, nome, data) "
                "VALUES (:apartamento, :nome, :data)",
                _ler_json("visitantes.json"),
            )
            con.execute("COMMIT")
        except Exception:
            con.execute("ROLLBACK")
            raise


# ---------------------------------------------------------------- consultas


def listar_areas() -> list[dict]:
    with conectar() as con:
        rows = con.execute("SELECT id, nome, taxa FROM areas ORDER BY id").fetchall()
    return [dict(r) for r in rows]


def obter_area(area_id: str) -> dict | None:
    with conectar() as con:
        row = con.execute(
            "SELECT id, nome, taxa FROM areas WHERE id = ?", (area_id,)
        ).fetchone()
    return dict(row) if row else None


def data_ocupada(area_id: str, data: str) -> bool:
    """Diz só se a data está ocupada. Nunca expõe de quem é a reserva."""
    with conectar() as con:
        row = con.execute(
            "SELECT 1 FROM reservas WHERE area = ? AND data = ? AND status = 'ativa'",
            (area_id, data),
        ).fetchone()
    return row is not None


def reservas_do_apartamento(apartamento: str) -> list[dict]:
    with conectar() as con:
        rows = con.execute(
            "SELECT codigo, area, data FROM reservas "
            "WHERE apartamento = ? AND status = 'ativa' ORDER BY data, codigo",
            (apartamento,),
        ).fetchall()
    return [dict(r) for r in rows]


def visitantes_do_apartamento(apartamento: str) -> list[dict]:
    with conectar() as con:
        rows = con.execute(
            "SELECT nome, data FROM visitantes WHERE apartamento = ? ORDER BY data, id",
            (apartamento,),
        ).fetchall()
    return [dict(r) for r in rows]


# ---------------------------------------------------------------- gravações


def _novo_codigo(con: sqlite3.Connection) -> str:
    """Gera um código inédito e o registra em `codigos_emitidos` (PK)."""
    while True:
        codigo = f"RSV-{secrets.token_hex(4).upper()}"
        try:
            con.execute("INSERT INTO codigos_emitidos (codigo) VALUES (?)", (codigo,))
            return codigo
        except sqlite3.IntegrityError:
            continue  # colisão improvável: tenta outro


def criar_reserva(apartamento: str, area_id: str, data: str) -> dict:
    """Grava a reserva. A exclusividade é decidida pelo índice único no INSERT.

    Levanta DataOcupada se já existir reserva ativa para a área e a data,
    inclusive quando outra requisição gravou no mesmo instante.
    """
    with conectar() as con:
        con.execute("BEGIN IMMEDIATE")
        try:
            codigo = _novo_codigo(con)
            con.execute(
                "INSERT INTO reservas (codigo, apartamento, area, data, status) "
                "VALUES (?, ?, ?, ?, 'ativa')",
                (codigo, apartamento, area_id, data),
            )
            con.execute("COMMIT")
        except sqlite3.IntegrityError as exc:
            con.execute("ROLLBACK")
            if "reservas" in str(exc) or "UNIQUE" in str(exc):
                raise DataOcupada() from exc
            raise
        except Exception:
            con.execute("ROLLBACK")
            raise
    return {"codigo": codigo, "area": area_id, "data": data}


def cancelar_reserva(apartamento: str, area_id: str, data: str) -> dict | None:
    """Cancela a reserva ativa do PRÓPRIO apartamento na área e data.

    O filtro por apartamento está no UPDATE: reservas de outro apartamento
    nunca são alteradas nem reveladas.
    """
    with conectar() as con:
        con.execute("BEGIN IMMEDIATE")
        row = con.execute(
            "SELECT codigo FROM reservas WHERE apartamento = ? AND area = ? "
            "AND data = ? AND status = 'ativa'",
            (apartamento, area_id, data),
        ).fetchone()
        if row is None:
            con.execute("ROLLBACK")
            return None
        con.execute(
            "UPDATE reservas SET status = 'cancelada' WHERE codigo = ? AND apartamento = ?",
            (row["codigo"], apartamento),
        )
        con.execute("COMMIT")
    return {"codigo": row["codigo"], "area": area_id, "data": data}


def autorizar_visitante(apartamento: str, nome: str, data: str) -> dict:
    with conectar() as con:
        con.execute(
            "INSERT INTO visitantes (apartamento, nome, data) VALUES (?, ?, ?)",
            (apartamento, nome, data),
        )
    return {"nome": nome, "data": data}


# ---------------------------------------------------------------- sessões


def registrar_sessao(session_id: str, apartamento: str) -> None:
    with conectar() as con:
        con.execute(
            "INSERT INTO sessoes (session_id, apartamento) VALUES (?, ?)",
            (session_id, apartamento),
        )


def apartamento_da_sessao(session_id: str) -> str | None:
    with conectar() as con:
        row = con.execute(
            "SELECT apartamento FROM sessoes WHERE session_id = ?", (session_id,)
        ).fetchone()
    return row["apartamento"] if row else None
