"""Punto de entrada para LangGraph Studio (langgraph dev --no-reload).

Studio pone su propia memoria (checkpointer y store), así que aquí se compila el
mismo grafo de grafo.py sin la memoria de SQLite.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from agente.grafo import construir  # noqa: E402

grafo = construir().compile()
