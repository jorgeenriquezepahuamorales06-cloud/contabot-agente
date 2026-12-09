"""ContaBot en código · página web local.

Uso:   python runner.py            (se abre el navegador en http://localhost:8000)
Salir: Ctrl+C en esta ventana

La página tiene dos partes:
  - El chat del prospecto (izquierda).
  - El panel del asesor (derecha): solicitudes que esperan aprobación, guardrails,
    kill-switch y la bitácora de auditoría.
"""
import asyncio
import sys
import threading
import webbrowser
from contextlib import asynccontextmanager
from pathlib import Path

import uvicorn
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel

from agente import config, mcp_cliente
from agente import gobernanza as gob
from agente import grafo as g

PUERTO = 8000
PAGINA = Path(__file__).resolve().parent / "web" / "index.html"
estado = {"grafo": None}


@asynccontextmanager
async def arranque(app):
    print("=" * 64)
    print("  ContaBot · agente de primer contacto · Contadores Demo (U4)")
    print("=" * 64)
    config.revisar_llaves()
    print(f"  Modelo: {config.CHAT_MODEL} (respaldo: {config.CHAT_MODEL_RESPALDO})")
    estado["grafo"] = g.crear_grafo()
    print("  Memoria: datos/memoria.sqlite (corto plazo) · datos/memoria_largo_plazo.sqlite (largo plazo)")
    herramientas_mcp = await asyncio.to_thread(mcp_cliente.herramientas)
    if herramientas_mcp:
        print(f"  Servidor MCP: {config.MCP_URL} -> {', '.join(h.name for h in herramientas_mcp)}")
    else:
        print(f"  Servidor MCP: SIN CONEXIÓN con {config.MCP_URL} (la FAQ no responderá hasta que conecte)")
    print(f"  Trazas en LangSmith: {'sí, proyecto ' + config.PROYECTO_TRAZAS if config.TRAZAS else 'no'}")
    print(f"  Guardrails: {', '.join(k for k, v in gob.leer_estado().items() if v and k in gob.GUARDRAILS) or 'ninguno'}")
    print(f"\n  Abre en el navegador: http://localhost:{PUERTO}")
    print("  Para apagar el agente presiona Ctrl+C\n")
    threading.Timer(1.5, webbrowser.open, [f"http://localhost:{PUERTO}"]).start()
    yield


app = FastAPI(lifespan=arranque)


class Mensaje(BaseModel):
    sesion: str
    texto: str = ""


class Decision(BaseModel):
    accion: str


class Interruptor(BaseModel):
    guardrail: str
    valor: bool


class KillSwitch(BaseModel):
    activar: bool


def _sesion_valida(sesion: str) -> str:
    sesion = (sesion or "").strip()
    if not sesion or len(sesion) > 80 or not all(c.isalnum() or c in "-_" for c in sesion):
        raise HTTPException(400, "Sesión no válida")
    return sesion


@app.get("/")
def pagina():
    return FileResponse(PAGINA)


@app.post("/api/chat")
def chat(m: Mensaje):
    sesion = _sesion_valida(m.sesion)
    r = g.conversar(estado["grafo"], sesion, m.texto, canal="web")
    print(f"  [{sesion[-6:]}] Prospecto > {gob.enmascarar(m.texto)[:100]}")
    print(f"           intención: {r['intencion'] or '-'} | herramientas: {', '.join(r['herramientas']) or 'ninguna'}"
          f" | bloqueos: {'; '.join(r['bloqueos']) or 'ninguno'}{' | ESPERA APROBACIÓN' if r['pendiente'] else ''}")
    if r.get("error"):
        print(f"           [Error] {r['error']}")
    return r


@app.get("/api/historial/{sesion}")
def ver_historial(sesion: str):
    sesion = _sesion_valida(sesion)
    return {"mensajes": g.historial(estado["grafo"], sesion),
            "pendiente": g.esperando_aprobacion(estado["grafo"], sesion) is not None}


@app.get("/api/pendientes")
def ver_pendientes():
    return g.pendientes()


@app.post("/api/pendientes/{sesion}")
def decidir(sesion: str, d: Decision):
    sesion = _sesion_valida(sesion)
    try:
        r = g.decidir(estado["grafo"], sesion, d.accion, asesor="asesor (página)")
    except ValueError as e:
        raise HTTPException(400, str(e))
    print(f"  >> Asesor: {d.accion} la solicitud de {sesion[-6:]} -> {r['estatus_solicitud']}")
    return r


@app.get("/api/control")
def control():
    return {"guardrails": {k: gob.activo(k) for k in gob.GUARDRAILS}, "nombres": gob.GUARDRAILS,
            "detenido": gob.detenido(), "bloqueos": gob.contar_bloqueos(),
            "auditoria": list(reversed(gob.leer_auditoria(40))),
            "mcp": {"url": config.MCP_URL, "conectado": bool(mcp_cliente.herramientas()),
                    "error": mcp_cliente.ultimo_error()}}


@app.post("/api/guardrails")
def cambiar_guardrail(i: Interruptor):
    if i.guardrail not in gob.GUARDRAILS:
        raise HTTPException(400, "Guardrail no válido")
    gob.guardar_estado({i.guardrail: i.valor})
    gob.auditar("asesor (página)", "cambio", i.guardrail, f"{gob.GUARDRAILS[i.guardrail]}: {'ON' if i.valor else 'off'}")
    print(f"  >> Guardrail {gob.GUARDRAILS[i.guardrail]}: {'ON' if i.valor else 'off'}")
    return {"ok": True}


@app.post("/api/kill-switch")
def kill_switch(k: KillSwitch):
    texto = gob.activar_kill_switch("asesor (página)") if k.activar else gob.reanudar("asesor (página)")
    print(f"  >> {texto}")
    return {"ok": True, "detenido": gob.detenido()}


if __name__ == "__main__":
    if sys.platform == "win32":
        sys.stdout.reconfigure(encoding="utf-8")
    uvicorn.run(app, host="127.0.0.1", port=PUERTO, log_level="warning")
