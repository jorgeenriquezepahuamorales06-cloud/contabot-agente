"""Esquema de estado de ContaBot: lo que el grafo recuerda de UNA conversación (un thread_id).

Se guarda solo lo necesario: la conversación visible, la decisión del clasificador y la
solicitud que espera aprobación. Los mensajes técnicos de herramientas de turnos anteriores
se borran al empezar cada turno (nodo entrada) para no gastar tokens ni guardar de más.
"""
from typing import Annotated, Literal, TypedDict

from langgraph.graph.message import add_messages
from pydantic import BaseModel, Field

REINICIO = "__reinicio__"


def por_turno(actual: list | None, nuevo: list | None) -> list:
    """Reductor: agrega a la lista, salvo que el nodo mande [REINICIO, ...] para empezar el turno en limpio."""
    nuevo = nuevo or []
    if nuevo and nuevo[0] == REINICIO:
        return list(nuevo[1:])
    return (actual or []) + nuevo


Intencion = Literal["faq", "prospecto", "asesoria_profesional", "fuera_de_alcance", "engano"]


class Estado(TypedDict, total=False):
    messages: Annotated[list, add_messages]          # memoria de corto plazo (checkpointer)
    sesion: str                                      # id de la conversación (= thread_id)
    bloqueado: bool                                  # un guardrail de entrada detuvo el mensaje
    intencion: str                                   # lo que decidió el clasificador en este turno
    confianza: float
    agente: str                                      # qué agente atiende el turno: faq, captura, escalamiento
    vueltas: int                                     # llamadas modelo <-> herramientas en este turno (tope)
    herramientas_usadas: Annotated[list[str], por_turno]   # se reinician en cada turno
    bloqueos: Annotated[list[str], por_turno]
    solicitud: dict | None                           # datos validados que esperan al asesor
    estatus_solicitud: str | None                    # None, pendiente, aprobada, rechazada, error_registro
    respuesta: str                                   # el texto final que ve el prospecto


class Clasificacion(BaseModel):
    """Salida estructurada del clasificador (orquestador)."""
    intencion: Intencion = Field(description="La intención del último mensaje del usuario")
    confianza: float = Field(ge=0, le=1, description="Qué tan seguro estás, de 0 a 1")
    resumen: str = Field(description="Una línea con lo que pide el usuario, sin datos personales")
