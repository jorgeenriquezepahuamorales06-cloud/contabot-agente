"""Configuración: lee el .env, prende las trazas de LangSmith y crea el modelo.

Las llaves SOLO se leen del archivo .env (python-dotenv); ninguna está escrita en el código.
Si falta la llave del modelo, el programa se detiene con un mensaje claro.
"""
import os
import sys
from pathlib import Path

from dotenv import load_dotenv
from langchain_core.rate_limiters import InMemoryRateLimiter
from langchain_google_genai import ChatGoogleGenerativeAI

RAIZ = Path(__file__).resolve().parent.parent
DATOS = RAIZ / "datos"
load_dotenv(RAIZ / ".env")

VERSION = "u4-v1"     # cambia este valor cuando ajustes prompts o guardrails: se ve en las trazas


def _var(nombre: str, default: str = "") -> str:
    return os.getenv(nombre, default).strip()


# ---- Modelo (gratuito) ----
API_KEY = _var("LLM_API_KEY")
CHAT_MODEL = _var("CHAT_MODEL", "gemini-3.5-flash-lite")
CHAT_MODEL_RESPALDO = _var("CHAT_MODEL_RESPALDO", "gemini-3.8-flash")

# ---- Servicios externos ----
SUPABASE_URL = _var("SUPABASE_URL").rstrip("/")
SUPABASE_KEY = _var("SUPABASE_KEY")                    # llave PÚBLICA (publishable/anon)
SUPABASE_AGENTE_CLAVE = _var("SUPABASE_AGENTE_CLAVE")  # clave propia del agente para sus 3 funciones
MCP_URL = _var("MCP_URL", "http://127.0.0.1:8001/mcp")
MCP_TOKEN = _var("MCP_TOKEN")

# ---- Observabilidad: LangSmith ----
TRAZAS = _var("LANGSMITH_TRACING", "false").lower() == "true" and bool(_var("LANGSMITH_API_KEY"))
if not TRAZAS:
    os.environ["LANGSMITH_TRACING"] = "false"
os.environ.setdefault("LANGSMITH_PROJECT", "contabot-u4")
PROYECTO_TRAZAS = os.environ["LANGSMITH_PROJECT"]

# Límite de uso del modelo: el plan gratuito de Gemini permite ~15 llamadas por minuto.
# Un solo limitador para todo el programa mantiene al agente en ~12 por minuto (evita el error 429).
LIMITE = InMemoryRateLimiter(requests_per_second=12 / 60, check_every_n_seconds=0.1, max_bucket_size=3)


def revisar_llaves() -> None:
    """Se llama al arrancar: sin la llave del modelo no tiene caso seguir."""
    if not API_KEY:
        sys.exit("Falta LLM_API_KEY en el archivo .env (copia env_example.txt como .env y pega tu llave).")
    faltan = [v for v in ("SUPABASE_URL", "SUPABASE_KEY", "SUPABASE_AGENTE_CLAVE") if not _var(v) or "TU-PROYECTO" in _var(v)]
    if faltan:
        print(f"  [Aviso] Falta {', '.join(faltan)} en el .env: registrar prospectos y escalaciones va a fallar.")
    if aviso := revisar_permisos_supabase():
        print(f"  [Aviso de seguridad] {aviso}")


def _gemini(modelo: str) -> ChatGoogleGenerativeAI:
    return ChatGoogleGenerativeAI(model=modelo, google_api_key=API_KEY,
                                  max_retries=2, timeout=60, rate_limiter=LIMITE)


def crear_llm(herramientas: list | None = None, esquema=None):
    """Modelo principal con modelo de respaldo (si el principal falla, entra el otro).

    - herramientas: liga SOLO las herramientas de ese agente (tool binding).
    - esquema: pide salida estructurada (Pydantic) en vez de texto.
    """
    def preparar(m):
        if esquema is not None:
            return m.with_structured_output(esquema)
        if herramientas:
            return m.bind_tools(herramientas)
        return m

    principal = preparar(_gemini(CHAT_MODEL))
    if CHAT_MODEL_RESPALDO and CHAT_MODEL_RESPALDO != CHAT_MODEL:
        return principal.with_fallbacks([preparar(_gemini(CHAT_MODEL_RESPALDO))])
    return principal


def revisar_permisos_supabase() -> str | None:
    """Permisos mínimos: el agente NO debe tener la llave secreta (service_role) que se salta el RLS."""
    if SUPABASE_KEY.startswith("sb_secret_"):
        return "SUPABASE_KEY es una llave secreta: usa la publishable y SUPABASE_AGENTE_CLAVE (supabase/permisos_minimos.sql)."
    return None
