"""Servicios externos con conexión DIRECTA: Supabase (API REST), correo (SMTP) y Telegram.

Manejo de errores:
  - Cada llamada tiene timeout y hasta 3 intentos con espera creciente.
  - Un error de permisos (401/403) no se reintenta: no se arregla solo.
  - Si al final falla, se lanza ServicioError con un mensaje claro; quien llama decide qué hacer
    (avisar al asesor, responder al prospecto, registrar en la auditoría).
  - El registro de prospectos usa upsert por solicitud_id: un reintento no duplica la fila.

SIMULAR["activo"] lo prende evaluar.py para que una evaluación no escriba en Supabase ni mande correos.
"""
import json
import smtplib
import ssl
import time
import urllib.error
import urllib.request
from email.message import EmailMessage

from . import config

SIMULAR = {"activo": False}
INTENTOS = 3


class ServicioError(RuntimeError):
    """Un servicio externo no respondió o rechazó la operación."""


def _http(url: str, metodo: str, datos: dict | None, encabezados: dict) -> dict | list | None:
    cuerpo = json.dumps(datos).encode("utf-8") if datos is not None else None
    ultimo = None
    for intento in range(INTENTOS):
        req = urllib.request.Request(url, data=cuerpo, method=metodo,
                                     headers={"Content-Type": "application/json", **encabezados})
        try:
            with urllib.request.urlopen(req, timeout=15) as r:
                texto = r.read().decode("utf-8")
                return json.loads(texto) if texto else None
        except urllib.error.HTTPError as e:
            ultimo = f"HTTP {e.code}: {e.read().decode('utf-8', 'ignore')[:200]}"
            if e.code in (400, 401, 403, 404, 409, 422):
                break
        except Exception as e:                     # sin red, DNS, timeout
            ultimo = f"{type(e).__name__}: {e}"
        time.sleep(1.0 * (intento + 1))
    raise ServicioError(ultimo or "error desconocido")


# ---------------- Supabase (directo, API REST) ----------------
def encabezados_supabase(llave: str) -> dict:
    """Las llaves antiguas (JWT, empiezan con eyJ) van en apikey y en Authorization;
    las nuevas (sb_publishable_ / sb_secret_) solo en apikey."""
    encabezados = {"apikey": llave}
    if llave.startswith("eyJ"):
        encabezados["Authorization"] = f"Bearer {llave}"
    return encabezados


def supabase_rpc(funcion: str, parametros: dict):
    """Llama una función de Supabase (permisos mínimos, ver supabase/permisos_minimos.sql).
    El agente usa la llave PÚBLICA más su clave propia: solo puede insertar por estas funciones;
    no puede leer, cambiar ni borrar ninguna tabla. Regresa el id que devuelve la función."""
    if SIMULAR["activo"]:
        return "simulado"
    if not config.SUPABASE_URL or not config.SUPABASE_KEY or not config.SUPABASE_AGENTE_CLAVE:
        raise ServicioError("falta SUPABASE_URL, SUPABASE_KEY o SUPABASE_AGENTE_CLAVE en el .env")
    url = f"{config.SUPABASE_URL}/rest/v1/rpc/{funcion}"
    return _http(url, "POST", {"p_clave": config.SUPABASE_AGENTE_CLAVE, **parametros},
                 encabezados_supabase(config.SUPABASE_KEY))


def bitacora(sesion: str, tipo: str, detalle: str) -> str:
    """Evento en la tabla bitacora de Supabase. Nunca detiene al agente si falla."""
    try:
        supabase_rpc("agente_bitacora", {"p_sesion": sesion, "p_tipo": tipo, "p_detalle": detalle[:500]})
        return "ok"
    except ServicioError as e:
        print(f"  [Bitácora Supabase] no se pudo guardar '{tipo}': {e}")
        return f"error: {e}"


# ---------------- Correo (SMTP, p. ej. Gmail con contraseña de aplicación) ----------------
DOMINIOS_FICTICIOS = {"ejemplo.com", "example.com", "dominio.com", "correo.com"}


def enviar_correo(para: str, asunto: str, cuerpo: str) -> str:
    host, usuario, clave = config._var("SMTP_HOST"), config._var("SMTP_USUARIO"), config._var("SMTP_PASSWORD")
    if SIMULAR["activo"] or not usuario or not clave:
        print(f"  [Correo simulado] Para: {para} | {asunto}")
        return "simulado"
    dominio = para.rsplit("@", 1)[-1].lower()
    if dominio in DOMINIOS_FICTICIOS:              # datos sintéticos de prueba: nunca escribir a un dominio ajeno
        alias = para.split("@")[0].replace(".", "-")
        cuenta, servidor = usuario.split("@", 1)
        print(f"  [Correo de prueba] {para} se redirige a tu propia cuenta (+{alias})")
        para = f"{cuenta}+{alias}@{servidor}"
    msg = EmailMessage()
    msg["From"], msg["To"], msg["Subject"] = usuario, para, asunto
    msg.set_content(cuerpo)
    ultimo = None
    for intento in range(INTENTOS):
        try:
            with smtplib.SMTP_SSL(host, int(config._var("SMTP_PORT", "465")),
                                  context=ssl.create_default_context(), timeout=20) as s:
                s.login(usuario, clave)
                s.send_message(msg)
            return "enviado"
        except smtplib.SMTPAuthenticationError as e:
            raise ServicioError(f"SMTP: usuario o contraseña de aplicación incorrectos ({e.smtp_code})") from None
        except Exception as e:
            ultimo = f"{type(e).__name__}: {e}"
            time.sleep(1.0 * (intento + 1))
    raise ServicioError(f"SMTP: {ultimo}")


# ---------------- Telegram (avisos al asesor) ----------------
def avisar_asesor(texto: str) -> str:
    token, chat = config._var("TELEGRAM_TOKEN"), config._var("TELEGRAM_CHAT_ID")
    if SIMULAR["activo"] or not token or not chat:
        print(f"  [Aviso al asesor simulado] {texto[:120]}")
        return "simulado"
    try:
        _http(f"https://api.telegram.org/bot{token}/sendMessage", "POST", {"chat_id": chat, "text": texto}, {})
        return "enviado"
    except ServicioError as e:
        print(f"  [Telegram] no se pudo avisar al asesor: {e}")
        return f"error: {e}"
