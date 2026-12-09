"""Cliente MCP: se conecta al servidor MCP EN LÍNEA (streamable HTTP) y trae sus herramientas.

El agente no tiene las llaves de Supabase del servidor MCP: solo conoce la URL y el token.
Las herramientas MCP son asíncronas; el grafo corre en hilos, así que cada llamada se ejecuta
con asyncio.run en su propio ciclo (cada llamada abre su propia sesión MCP, sin estado).
"""
import asyncio
import threading
import time
from datetime import timedelta

from langchain_mcp_adapters.client import MultiServerMCPClient

from . import config

_cache = {"herramientas": [], "hora": 0.0, "error": ""}
_candado = threading.Lock()
REINTENTAR_CADA = 30          # segundos: si el servidor estaba caído, se vuelve a intentar


def configuracion() -> dict:
    """La configuración del cliente MCP (sale en la captura obligatoria de la sección 3)."""
    encabezados = {"Authorization": f"Bearer {config.MCP_TOKEN}"} if config.MCP_TOKEN else {}
    return {
        "faq": {
            "transport": "streamable_http",
            "url": config.MCP_URL,
            "headers": encabezados,
            "timeout": timedelta(seconds=60),     # Render gratuito tarda en "despertar"
        }
    }


def herramientas() -> list:
    """Herramientas del servidor MCP. Si el servidor no responde regresa [] y anota el error."""
    with _candado:
        if _cache["herramientas"] or time.time() - _cache["hora"] < REINTENTAR_CADA:
            return _cache["herramientas"]
        try:
            lista = asyncio.run(MultiServerMCPClient(configuracion()).get_tools())
            _cache.update(herramientas=lista, error="")
        except Exception as e:                                    # servidor caído, token mal, sin red
            raise_msg = getattr(e, "exceptions", None)
            detalle = f"{type(e).__name__}: {raise_msg[0] if raise_msg else e}"
            _cache.update(herramientas=[], error=detalle)
            print(f"  [MCP] No pude conectar con {config.MCP_URL}: {detalle[:200]}")
        _cache["hora"] = time.time()
        return _cache["herramientas"]


def ultimo_error() -> str:
    return _cache["error"]


def reiniciar() -> None:
    """Olvida la conexión (lo usan las pruebas para simular que el servidor se cayó)."""
    _cache.update(herramientas=[], hora=0.0, error="")


def invocar(herramienta, argumentos: dict) -> str:
    """Ejecuta una herramienta MCP desde código síncrono."""
    resultado = asyncio.run(herramienta.ainvoke(argumentos))
    if isinstance(resultado, list):           # algunas versiones regresan bloques de contenido
        resultado = " ".join(b.get("text", str(b)) if isinstance(b, dict) else str(b) for b in resultado)
    return str(resultado)
