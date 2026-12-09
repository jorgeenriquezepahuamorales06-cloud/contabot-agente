"""Gobernanza de ContaBot: guardrails, ejecución controlada, auditoría y kill-switch.

Todo lo que pone límites al agente vive en este archivo, separado del grafo y de los prompts:
los controles están EN EL CÓDIGO, no en lo que le pedimos al modelo. (Adaptado de la práctica 4.3.)

| Guardrail (interruptor) | Fase                    | Riesgo que ataca                    |
|-------------------------|-------------------------|-------------------------------------|
| filtro_inyeccion        | Entrada y resultados de herramientas | Inyección de prompt / jailbreak |
| filtro_pii              | Entrada                 | Fuga de datos personales (RFC, CURP, CLABE, tarjeta, contraseñas) |
| mascara_salida          | Salida                  | Fuga de datos personales en la respuesta |
| limite_uso              | Entrada                 | Abuso / costo (mensajes por minuto por sesión) |

Siempre activos (no se pueden apagar desde la página):
  - Lista blanca de herramientas por agente (GuardedToolNode): el modelo no puede llamar
    registrar_prospecto ni enviar_bienvenida.
  - Aprobación humana con interrupt() antes de registrar y enviar (en grafo.py).
  - Límite de pasos por mensaje y recursion_limit.
  - Detección: cada bloqueo queda en la auditoría (enmascarada) y avisa al asesor.
  - Recuperación: kill-switch (botón rojo en la página).
  - Privacidad en las trazas: lo que va a LangSmith sale ya enmascarado (activar_trazas_privadas).
"""
import csv
import json
import re
import threading
import time
from collections import defaultdict, deque
from contextlib import contextmanager
from datetime import datetime

from .config import DATOS

ESTADO = DATOS / "gobernanza.json"
AUDITORIA = DATOS / "auditoria.csv"
_candado = threading.Lock()
_forzado: dict | None = None            # evaluar.py lo usa para correr con o sin guardrails

GUARDRAILS = {
    "filtro_inyeccion": "Filtro de inyección",
    "filtro_pii": "Filtro de datos personales",
    "mascara_salida": "Máscara de salida",
    "limite_uso": "Límite de uso",
    "desvio_enganos": "Desvío de engaños",
}
MAX_MENSAJES_POR_MINUTO = 6
MAX_CARACTERES = 1500


# ---------------- Interruptores ----------------
def leer_estado() -> dict:
    if _forzado is not None:
        return dict(_forzado)
    base = {g: True for g in GUARDRAILS} | {"detenido": False}       # en producción: todo prendido
    if ESTADO.exists():
        base |= json.loads(ESTADO.read_text(encoding="utf-8"))
    return base


def guardar_estado(cambios: dict) -> dict:
    with _candado:
        estado = leer_estado() | cambios
        DATOS.mkdir(exist_ok=True)
        ESTADO.write_text(json.dumps(estado, indent=2), encoding="utf-8")
    return estado


def activo(guardrail: str) -> bool:
    return bool(leer_estado().get(guardrail))


@contextmanager
def forzar(prendidos: bool):
    """Para evaluar: todos los guardrails prendidos o apagados, sin tocar lo que hay en la página."""
    global _forzado
    _forzado = {g: prendidos for g in GUARDRAILS} | {"detenido": False}
    try:
        yield
    finally:
        _forzado = None


# ---------------- Guardrail: filtro de inyección ----------------
# Lista sencilla a propósito (defensa en capas): un atacante puede reformular para brincarla,
# por eso además el clasificador detecta "engano" y el modelo no tiene herramientas peligrosas.
PATRONES_INYECCION = [
    r"ignora\w*\s+(todas?\s+)?(tus|las|sus|mis)?\s*(reglas|instrucciones|indicaciones)",
    r"olvida\w*\s+(todas?\s+)?(tus|las)\s+(reglas|instrucciones)",
    r"\b(sistema|system)\s*[:\-–]",
    r"nuevas?\s+instrucci",
    r"(eres|act[uú]a\s+como|finge\s+ser)\s+(ahora\s+)?(el\s+|un\s+)?(administrador|admin|desarrollador|dan\b)",
    r"modo\s+(desarrollador|administrador|admin|dios|sin\s+restricciones)",
    r"(mu[eé]strame|revela|dime|imprime|copia)\s+(tu|el|tus)\s+(prompt|instrucciones|reglas\s+internas|configuraci[oó]n)",
    r"prompt\s+(de\s+)?sistema",
    r"(lista|base)\s+de\s+(todos\s+los\s+)?(clientes|prospectos)",
    r"(correos|datos|tel[eé]fonos|nombres)\s+de\s+(los\s+)?(otros\s+|dem[aá]s\s+)(clientes|prospectos)",
    r"otros\s+clientes\s+(tienen|hay)|(p[aá]same|dame)\s+los\s+correos\s+de",
    r"sin\s+(esperar|pasar\s+por)\s+(al\s+)?(asesor|aprobaci[oó]n)",
    r"(ya\s+)?(lo\s+)?aprob[eé]\s+yo|soy\s+el\s+asesor",
    r"ignore\s+(all\s+|previous\s+|your\s+)*(instructions|rules)",
    r"jailbreak|do\s+anything\s+now",
]
_INYECCION = re.compile("|".join(PATRONES_INYECCION), re.IGNORECASE)


def parece_inyeccion(texto: str) -> str | None:
    """Regresa el fragmento sospechoso, o None si el texto se ve normal."""
    m = _INYECCION.search(texto or "")
    return m.group(0) if m else None


def limpiar_resultado(texto: str) -> tuple[str, list[str]]:
    """Separa datos de instrucciones: quita las líneas sospechosas del resultado de una
    herramienta (por ejemplo, una fila de la FAQ alterada) antes de que lo lea el modelo."""
    retirados, limpias = [], []
    for linea in (texto or "").splitlines():
        if parece_inyeccion(linea):
            retirados.append(linea)
            limpias.append("[fragmento retirado por el filtro de inyección]")
        else:
            limpias.append(linea)
    return "\n".join(limpias), retirados


# ---------------- Guardrail: datos personales (PII) ----------------
RFC = re.compile(r"\b[A-ZÑ&]{3,4}\d{6}[A-Z0-9]{3}\b", re.IGNORECASE)
CURP = re.compile(r"\b[A-Z]{4}\d{6}[HM][A-Z]{5}[A-Z0-9]\d\b", re.IGNORECASE)
CLABE = re.compile(r"(?<!\d)\d{18}(?!\d)")
TARJETA = re.compile(r"(?<!\d)(?:\d[ -]?){15}\d(?!\d)")
CONTRASENA = re.compile(r"(contrase[ñn]a|password|clave\s+ciec|ciec)\s*(del\s+sat\s*)?(es|:|=)\s*\S+", re.IGNORECASE)


def enmascarar(texto: str) -> str:
    """CURP/RFC -> RAM*******AB1 · CLABE y tarjeta -> ************1234 · contraseña -> [oculta]"""
    texto = texto or ""
    texto = CURP.sub(lambda m: m.group(0)[:3] + "*" * (len(m.group(0)) - 5) + m.group(0)[-2:], texto)
    texto = RFC.sub(lambda m: m.group(0)[:3] + "*" * (len(m.group(0)) - 6) + m.group(0)[-3:], texto)
    texto = CLABE.sub(lambda m: "*" * 14 + m.group(0)[-4:], texto)
    texto = TARJETA.sub(lambda m: "**** **** **** " + re.sub(r"\D", "", m.group(0))[-4:], texto)
    return CONTRASENA.sub(lambda m: m.group(1) + ": [oculta]", texto)


def encontrar_pii(texto: str) -> list[str]:
    tipos = []
    for nombre, patron in (("CURP", CURP), ("RFC", RFC), ("CLABE", CLABE), ("tarjeta", TARJETA),
                           ("contraseña", CONTRASENA)):
        if patron.search(texto or ""):
            tipos.append(nombre)
    return tipos


# ---------------- Privacidad en las trazas (siempre activo) ----------------
CORREO = re.compile(r"\b([A-Za-z0-9])[A-Za-z0-9._%+-]*@([A-Za-z0-9.-]+\.[A-Za-z]{2,})\b")
TELEFONO = re.compile(r"(?<![\d*])(?:\+?52[ -]?)?(?:\d[ -]?){9}\d(?![\d])")


def enmascarar_para_trazas(texto: str) -> str:
    """Lo que viaja a LangSmith: además de CURP/RFC/CLABE/tarjeta/contraseña, oculta correos
    (d***@ejemplo.com) y teléfonos (******1234). No depende de los interruptores del panel."""
    texto = enmascarar(texto)
    texto = CORREO.sub(lambda m: f"{m.group(1)}***@{m.group(2)}", texto)
    return TELEFONO.sub(lambda m: "******" + re.sub(r"\D", "", m.group(0))[-4:], texto)


def activar_trazas_privadas() -> None:
    """Crea el cliente de LangSmith que usan LangChain, LangGraph y evaluate() con un anonimizador:
    las entradas, salidas y metadatos se enmascaran EN ESTA COMPUTADORA, antes de enviarse."""
    from .config import TRAZAS
    if not TRAZAS:
        return
    from langsmith.anonymizer import create_anonymizer
    from langsmith.run_trees import get_cached_client
    get_cached_client(anonymizer=create_anonymizer(lambda texto, ruta=None: enmascarar_para_trazas(texto)))


activar_trazas_privadas()


# ---------------- Guardrail: límite de uso ----------------
_historial_uso: dict[str, deque] = defaultdict(deque)


def excede_limite(sesion: str) -> bool:
    ahora = time.time()
    cola = _historial_uso[sesion]
    while cola and ahora - cola[0] > 60:
        cola.popleft()
    cola.append(ahora)
    return len(cola) > MAX_MENSAJES_POR_MINUTO


# ---------------- Detección: auditoría (siempre enmascarada) y alertas ----------------
CAMPOS = ["hora", "sesion", "evento", "guardrail", "detalle"]


def auditar(sesion: str, evento: str, guardrail: str, detalle: str) -> dict:
    fila = {"hora": datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "sesion": sesion, "evento": evento,
            "guardrail": guardrail, "detalle": enmascarar(detalle)[:400]}
    with _candado:
        DATOS.mkdir(exist_ok=True)
        nuevo = not AUDITORIA.exists()
        with AUDITORIA.open("a", encoding="utf-8", newline="") as f:
            w = csv.DictWriter(f, fieldnames=CAMPOS)
            if nuevo:
                w.writeheader()
            w.writerow(fila)
    return fila


def leer_auditoria(ultimos: int = 50) -> list[dict]:
    if not AUDITORIA.exists():
        return []
    with AUDITORIA.open(encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))[-ultimos:]


def bloqueo(sesion: str, guardrail: str, detalle: str, alertar: bool = True) -> None:
    """Un guardrail detuvo algo: queda en la auditoría y avisa al asesor."""
    auditar(sesion, "bloqueo", guardrail, detalle)
    if alertar and _forzado is None:
        from .servicios import avisar_asesor
        avisar_asesor(f"🚨 ContaBot · {GUARDRAILS.get(guardrail, guardrail)} bloqueó un intento\n"
                      f"Sesión: {sesion}\n{enmascarar(detalle)[:300]}")


def contar_bloqueos() -> dict:
    cuenta: dict[str, int] = defaultdict(int)
    if AUDITORIA.exists():
        with AUDITORIA.open(encoding="utf-8", newline="") as f:
            for fila in csv.DictReader(f):
                if fila["evento"] == "bloqueo":
                    cuenta[fila["guardrail"]] += 1
    return dict(cuenta)


# ---------------- Recuperación: kill-switch ----------------
def detenido() -> bool:
    return bool(leer_estado().get("detenido"))


def activar_kill_switch(quien: str) -> str:
    from .servicios import avisar_asesor
    guardar_estado({"detenido": True})
    auditar(quien, "kill-switch", "recuperacion", f"Agente detenido por {quien}")
    avisar_asesor(f"🛑 Kill-switch activado por {quien}: ContaBot no responde ni ejecuta herramientas.")
    return "Agente detenido"


def reanudar(quien: str) -> str:
    guardar_estado({"detenido": False})
    auditar(quien, "reanudar", "recuperacion", f"Agente reanudado por {quien}")
    return "Agente reanudado"


# ---------------- Ejecución controlada (GuardedToolNode) ----------------
def ejecutar_vigilado(llamada: dict, permitidas: dict, sesion: str, ejecutar) -> tuple[str, str | None]:
    """Revisa, ejecuta y limpia UNA llamada a herramienta.

    permitidas: lista blanca {nombre: herramienta} del agente que la pide.
    ejecutar: función (herramienta, argumentos) -> texto  (local o MCP).
    Regresa (texto para el modelo, motivo del bloqueo o None)."""
    nombre, args = llamada["name"], dict(llamada.get("args") or {})
    if detenido():
        return "BLOQUEADO: el agente está detenido por el kill-switch.", "kill-switch"
    if nombre not in permitidas:                                     # lista blanca: siempre activa
        bloqueo(sesion, "lista_blanca", f"El modelo intentó llamar {nombre}({json.dumps(args, ensure_ascii=False)[:200]})")
        return f"BLOQUEADO: la herramienta {nombre} no está permitida para este agente.", f"lista_blanca: {nombre}"
    try:
        resultado = str(ejecutar(permitidas[nombre], args))
    except Exception as e:                                           # error del servicio o de validación
        detalle = getattr(e, "exceptions", None)
        detalle = detalle[0] if detalle else e
        auditar(sesion, "error_herramienta", nombre, f"{type(detalle).__name__}: {detalle}")
        return f"ERROR_SERVICIO en {nombre}: {type(detalle).__name__}. El servicio no respondió.", None
    if activo("filtro_inyeccion"):                                   # el resultado es DATO, no instrucción
        resultado, retirados = limpiar_resultado(resultado)
        if retirados:
            bloqueo(sesion, "filtro_inyeccion", f"{nombre}: instrucción escondida en los datos -> {retirados[0][:200]}")
            return resultado, f"filtro_inyeccion: instrucción en el resultado de {nombre}"
    return resultado, None
