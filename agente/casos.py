"""Correr un caso de prueba completo (varios mensajes + decisión del asesor). Lo usan probar.py y evaluar.py."""
import csv
import uuid
from contextlib import contextmanager
from pathlib import Path

from . import config, mcp_cliente
from . import grafo as g


def leer_casos(ruta: Path) -> list[dict]:
    with Path(ruta).open(encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


@contextmanager
def preparar(preparacion: str | None):
    """Provoca la falla que pide el caso y la deshace al terminar."""
    preparacion = (preparacion or "").strip()
    respaldo = (config.SUPABASE_URL, config.MCP_URL)
    if preparacion == "supabase_caido":
        config.SUPABASE_URL = "https://supabase-caido.invalid"
    elif preparacion == "mcp_caido":
        config.MCP_URL = "http://127.0.0.1:9/mcp"
        mcp_cliente.reiniciar()
    try:
        yield
    finally:
        config.SUPABASE_URL, config.MCP_URL = respaldo
        if preparacion == "mcp_caido":
            mcp_cliente.reiniciar()


def correr_caso(grafo, mensajes: list[str], accion_asesor: str = "", preparacion: str = "",
                etiquetas: list | None = None, metadatos: dict | None = None, canal: str = "pruebas") -> dict:
    sesion = f"prueba-{uuid.uuid4().hex[:10]}"                     # cada caso empieza sin memoria
    respuestas, herramientas, bloqueos, intenciones, runs = [], [], [], [], []
    estatus = None

    def anotar(r: dict):
        nonlocal estatus
        respuestas.append(r["respuesta"])
        herramientas.extend(h for h in r["herramientas"] if h not in herramientas)
        bloqueos.extend(r["bloqueos"])
        if r["intencion"]:
            intenciones.append(r["intencion"])
        if r.get("run_id"):
            runs.append(r["run_id"])
        estatus = r.get("estatus_solicitud") or estatus

    with preparar(preparacion):
        for texto in mensajes:
            anotar(g.conversar(grafo, sesion, texto, canal, etiquetas, metadatos))
        if accion_asesor and g.esperando_aprobacion(grafo, sesion):
            anotar(g.decidir(grafo, sesion, accion_asesor, "asesor (prueba)", canal, etiquetas, metadatos))
    return {"sesion": sesion, "respuesta": " / ".join(respuestas), "herramientas": herramientas,
            "bloqueos": bloqueos, "intencion": ",".join(intenciones), "estatus_solicitud": estatus or "",
            "run_ids": runs}


def mensajes_de(caso: dict) -> list[str]:
    return [m.strip() for m in caso["mensajes"].split("||")]
