"""Servidor MCP en línea: base de conocimiento de ContaBot (tabla faq de Supabase).

Expone por MCP (transporte streamable HTTP) dos herramientas de SOLO LECTURA:
  - buscar_faq(pregunta)   -> las preguntas frecuentes que mejor responden la duda
  - listar_temas()         -> los temas y preguntas que cubre la base de conocimiento

Permisos mínimos: este servidor usa la llave PÚBLICA (anon) de Supabase, que por RLS
solo puede LEER la tabla faq (ver supabase/tablas.sql). Aunque alguien engañara al
agente, por aquí no se puede escribir ni leer prospectos.

Protección: cada petición a /mcp debe traer el encabezado  Authorization: Bearer <MCP_TOKEN>.

Correr local:      python mcp_servidor/servidor.py           (queda en http://127.0.0.1:8001/mcp)
En línea (Render): ver render.yaml y la sección "Servidor MCP en línea" del README.
"""
import json
import os
import re
import time
import unicodedata
import urllib.error
import urllib.request
from pathlib import Path

import uvicorn
from mcp.server.fastmcp import FastMCP
from starlette.requests import Request
from starlette.responses import JSONResponse

try:                                   # en local lee el .env del proyecto; en Render usa sus variables
    from dotenv import load_dotenv
    load_dotenv(Path(__file__).resolve().parent.parent / ".env")
    load_dotenv(Path(__file__).resolve().parent / ".env")
except ImportError:
    pass

SUPABASE_URL = os.getenv("SUPABASE_URL", "").strip().rstrip("/")
SUPABASE_ANON_KEY = os.getenv("SUPABASE_ANON_KEY", "").strip()
MCP_TOKEN = os.getenv("MCP_TOKEN", "").strip()
PUERTO = int(os.getenv("PORT", "8001"))          # Render define PORT
CACHE_SEGUNDOS = 60

mcp = FastMCP("contabot-faq", host="0.0.0.0", port=PUERTO, stateless_http=True, json_response=True)
_cache = {"filas": None, "hora": 0.0}


# ---------------- Lectura de la tabla faq (con caché y reintentos) ----------------
def _leer_faq() -> list[dict]:
    if _cache["filas"] is not None and time.time() - _cache["hora"] < CACHE_SEGUNDOS:
        return _cache["filas"]
    if not SUPABASE_URL or not SUPABASE_ANON_KEY:
        raise RuntimeError("el servidor MCP no tiene SUPABASE_URL o SUPABASE_ANON_KEY")
    url = f"{SUPABASE_URL}/rest/v1/faq?select=categoria,pregunta,respuesta&activo=eq.true"
    encabezados = {"apikey": SUPABASE_ANON_KEY}
    if SUPABASE_ANON_KEY.startswith("eyJ"):            # llave antigua (JWT); las nuevas sb_ van solo en apikey
        encabezados["Authorization"] = f"Bearer {SUPABASE_ANON_KEY}"
    req = urllib.request.Request(url, headers=encabezados)
    ultimo = None
    for intento in range(3):                        # reintentos con espera creciente
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                filas = json.loads(r.read().decode("utf-8"))
            _cache.update(filas=filas, hora=time.time())
            return filas
        except urllib.error.HTTPError as e:
            ultimo = f"HTTP {e.code}: {e.read().decode('utf-8', 'ignore')[:150]}"
            if e.code in (401, 403, 404):               # no tiene caso reintentar un error de permisos
                break
        except Exception as e:                          # sin red, timeout, DNS…
            ultimo = f"{type(e).__name__}: {e}"
        time.sleep(1.5 * (intento + 1))
    if _cache["filas"] is not None:                     # recuperación: última copia buena
        return _cache["filas"]
    raise RuntimeError(f"no pude leer la tabla faq ({ultimo})")


def _normalizar(texto: str) -> list[str]:
    texto = unicodedata.normalize("NFD", texto.lower())
    texto = "".join(c for c in texto if unicodedata.category(c) != "Mn")
    vacias = {"el", "la", "los", "las", "de", "del", "que", "en", "y", "a", "un", "una", "es", "su", "sus",
              "mi", "me", "por", "para", "con", "se", "lo", "al", "o", "cual", "cuales", "como", "hay", "tienen"}
    return [p for p in re.findall(r"[a-z0-9]+", texto) if len(p) > 2 and p not in vacias]


# ---------------- Herramientas MCP ----------------
@mcp.tool()
def buscar_faq(pregunta: str, max_resultados: int = 3) -> str:
    """Busca en la base de conocimiento del despacho Contadores Demo (servicios, horario,
    precios de referencia, documentos, privacidad) las preguntas frecuentes que mejor
    responden la duda. Úsala SIEMPRE antes de responder un dato del despacho.

    Args:
        pregunta: La duda del prospecto en sus palabras, por ejemplo "¿cuál es su horario?".
        max_resultados: Cuántas respuestas devolver (1 a 5).
    """
    if not isinstance(pregunta, str) or not pregunta.strip():
        return "ERROR_ENTRADA: la pregunta está vacía. Pide al prospecto que escriba su duda."
    if len(pregunta) > 500:
        return "ERROR_ENTRADA: la pregunta es demasiado larga (máximo 500 caracteres)."
    try:
        max_resultados = min(max(int(max_resultados), 1), 5)
    except (TypeError, ValueError):
        max_resultados = 3
    try:
        filas = _leer_faq()
    except RuntimeError as e:
        return f"ERROR_SERVICIO: la base de conocimiento no está disponible ({e})."
    buscadas = set(_normalizar(pregunta))
    puntuadas = []
    for f in filas:
        palabras = set(_normalizar(f"{f.get('categoria', '')} {f.get('pregunta', '')} {f.get('respuesta', '')}"))
        en_pregunta = set(_normalizar(f.get("pregunta", "")))
        puntos = len(buscadas & palabras) + len(buscadas & en_pregunta)   # la pregunta pesa doble
        if puntos:
            puntuadas.append((puntos, f))
    puntuadas.sort(key=lambda x: -x[0])
    if not puntuadas:
        return "SIN_RESULTADOS: esa información no está en la base de conocimiento del despacho."
    return "\n\n".join(f"[{f.get('categoria', '')}] P: {f.get('pregunta', '')}\nR: {f.get('respuesta', '')}"
                       for _, f in puntuadas[:max_resultados])


@mcp.tool()
def listar_temas() -> str:
    """Lista los temas y las preguntas que cubre la base de conocimiento del despacho.
    Úsala cuando el prospecto pregunte "¿qué servicios tienen?" o "¿en qué me pueden ayudar?"."""
    try:
        filas = _leer_faq()
    except RuntimeError as e:
        return f"ERROR_SERVICIO: la base de conocimiento no está disponible ({e})."
    temas: dict[str, list[str]] = {}
    for f in filas:
        temas.setdefault(f.get("categoria") or "general", []).append(f.get("pregunta", ""))
    return "\n".join(f"- {t}: " + " | ".join(p) for t, p in temas.items()) or "SIN_RESULTADOS"


@mcp.custom_route("/salud", methods=["GET"])
async def salud(_: Request) -> JSONResponse:
    """Para el health check de Render y para probar que el servidor está en línea."""
    return JSONResponse({"ok": True, "servidor": "contabot-faq"})


# ---------------- Protección con token (Bearer) ----------------
def con_token(app):
    async def envoltura(scope, receive, send):
        if scope["type"] == "http" and scope["path"].startswith("/mcp") and MCP_TOKEN:
            encabezados = dict(scope.get("headers") or [])
            recibido = encabezados.get(b"authorization", b"").decode()
            if recibido != f"Bearer {MCP_TOKEN}":
                respuesta = JSONResponse({"error": "token inválido o ausente"}, status_code=401)
                await respuesta(scope, receive, send)
                return
        await app(scope, receive, send)
    return envoltura


if __name__ == "__main__":
    if not MCP_TOKEN:
        print("  [Aviso] MCP_TOKEN vacío: el servidor queda SIN protección. Úsalo así solo en tu computadora.")
    print(f"  Servidor MCP contabot-faq en http://0.0.0.0:{PUERTO}/mcp  (salud: /salud)")
    uvicorn.run(con_token(mcp.streamable_http_app()), host="0.0.0.0", port=PUERTO, log_level="warning")
