"""Caminhos e configurações do projeto."""

import os
from pathlib import Path

from dotenv import load_dotenv

RAIZ = Path(__file__).resolve().parents[2]
load_dotenv(RAIZ / ".env")

# Dados iniciais do condomínio (somente leitura: nunca são alterados).
DADOS = RAIZ / "dados"

# Estado mutável: banco do condomínio e banco das sessões do ADK.
VAR = Path(os.getenv("AURORA_DIR_DADOS") or RAIZ / "var")
BANCO_CONDOMINIO = VAR / "condominio.db"
BANCO_SESSOES = VAR / "sessoes.db"

APP_NAME = "residencial_aurora"

# Modelo Gemini de cada agente (configurável pelo .env).
MODELO = os.getenv("AURORA_MODELO") or "gemini-3.1-flash-lite"
