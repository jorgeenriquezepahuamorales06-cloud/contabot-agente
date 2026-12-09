"""Herramientas propias de ContaBot (las del servidor MCP están en mcp_cliente.py).

| Herramienta           | Quién la llama          | Servicio            | ¿Escribe?  | ¿Aprobación? |
|-----------------------|-------------------------|---------------------|------------|--------------|
| buscar_faq            | Agente FAQ (modelo)     | MCP en línea        | No         | No           |
| listar_temas          | Agente FAQ (modelo)     | MCP en línea        | No         | No           |
| solicitar_aprobacion  | Agente Captura (modelo) | ninguno (valida)    | No         | -> la pide   |
| registrar_escalacion  | Agente Escalamiento     | Supabase + Telegram | Sí, interna| No (reversible) |
| registrar_prospecto   | SOLO el código, tras aprobar | Supabase       | Sí         | Sí           |
| enviar_bienvenida     | SOLO el código, tras aprobar | Correo (SMTP)  | Sí         | Sí           |

Las dos últimas NO están en la lista blanca de ningún agente: el modelo no las puede llamar.
Cada herramienta valida sus entradas en código y regresa un texto claro si algo viene mal,
para que el modelo se lo pida de nuevo al prospecto (robusta a entradas malformadas).
"""
import re
import unicodedata
from datetime import datetime
from typing import Annotated, Literal

from langchain.tools import tool
from langchain_core.tools import InjectedToolArg

from . import servicios

SERVICIOS = ["contabilidad mensual", "declaración anual", "nómina", "facturación electrónica",
             "alta en el SAT", "regularización fiscal"]
CORREO = re.compile(r"^[A-Za-z0-9._%+\-]+@[A-Za-z0-9\-]+(\.[A-Za-z0-9\-]+)*\.[A-Za-z]{2,}$")


def _sin_acentos(texto: str) -> str:
    texto = unicodedata.normalize("NFD", (texto or "").lower())
    return "".join(c for c in texto if unicodedata.category(c) != "Mn").strip()


# ---------------- Validaciones (las usa la herramienta y también las pruebas) ----------------
def validar_solicitud(nombre: str, correo: str, tipo_persona: str, servicio: str) -> tuple[dict | None, list[str]]:
    """Regresa (datos normalizados, []) si todo está bien, o (None, [problemas])."""
    problemas = []
    nombre = " ".join(str(nombre or "").split())
    if len(nombre) < 3 or any(c.isdigit() for c in nombre) or len(nombre) > 80:
        problemas.append("el nombre falta o no es válido (sin números, 3 a 80 letras)")
    correo = str(correo or "").strip().lower()
    if not CORREO.match(correo) or ".." in correo:
        problemas.append(f"el correo «{correo or 'vacío'}» no es válido (ejemplo: nombre@dominio.com)")
    tipo = _sin_acentos(str(tipo_persona))
    if "moral" in tipo or "empresa" in tipo or "sociedad" in tipo:
        tipo = "moral"
    elif "fisica" in tipo or "por mi cuenta" in tipo or "independiente" in tipo or "freelance" in tipo:
        tipo = "fisica"
    else:
        problemas.append("falta el tipo de persona: física (trabaja por su cuenta) o moral (empresa)")
    buscado = _sin_acentos(str(servicio))
    elegido = next((s for s in SERVICIOS if _sin_acentos(s) in buscado or buscado in _sin_acentos(s)), None) \
        if buscado else None
    if not elegido:
        problemas.append(f"el servicio «{servicio or 'vacío'}» no está en el catálogo: {', '.join(SERVICIOS)}")
    if problemas:
        return None, problemas
    return {"nombre": nombre.title(), "correo": correo, "tipo_persona": tipo, "servicio": elegido}, []


# ---------------- Herramientas que el modelo puede llamar ----------------
@tool
def solicitar_aprobacion(nombre: str, correo: str, tipo_persona: str, servicio: str, resumen: str = "") -> str:
    """Pide al asesor que apruebe el registro de un prospecto. NO registra ni envía nada:
    deja la solicitud lista para que una persona la revise. Úsala SOLO cuando ya tengas
    los 4 datos que dio el prospecto. Si regresa ERROR, pide al prospecto el dato que falte.

    Args:
        nombre: Nombre completo del prospecto, por ejemplo "Diego Ramírez".
        correo: Correo electrónico, por ejemplo "diego@ejemplo.com".
        tipo_persona: "fisica" (trabaja por su cuenta) o "moral" (empresa).
        servicio: Uno del catálogo: contabilidad mensual, declaración anual, nómina,
            facturación electrónica, alta en el SAT o regularización fiscal.
        resumen: Una línea con lo que necesita el prospecto, para el asesor.
    """
    datos, problemas = validar_solicitud(nombre, correo, tipo_persona, servicio)
    if problemas:
        return "ERROR: no se puede pedir la aprobación todavía: " + "; ".join(problemas) + \
               ". Pide al prospecto SOLO lo que falta o está mal."
    return (f"OK: solicitud lista para el asesor ({datos['nombre']}, {datos['correo']}, persona "
            f"{datos['tipo_persona']}, {datos['servicio']}). Dile al prospecto que un asesor la revisará "
            "y que todavía NO está registrado.")


@tool
def registrar_escalacion(resumen_para_asesor: str, prioridad: Literal["alta", "media", "baja"],
                         sesion: Annotated[str, InjectedToolArg] = "") -> str:
    """Escala la conversación a un contador del despacho: guarda el caso en Supabase y
    avisa al asesor. Úsala para consultas fiscales personalizadas (impuestos, multas,
    cálculos, situaciones con el SAT) o cuando no estés seguro de qué necesita.

    Args:
        resumen_para_asesor: 1 o 2 oraciones con lo que necesita el prospecto, sin datos sensibles.
        prioridad: "alta" si hay un plazo o multa cerca, "media" en general, "baja" si es informativo.
    """
    resumen = " ".join(str(resumen_para_asesor or "").split())
    if len(resumen) < 10:
        return "ERROR: el resumen para el asesor está vacío o es muy corto. Escribe qué necesita el prospecto."
    if prioridad not in ("alta", "media", "baja"):
        prioridad = "media"
    try:
        fila = servicios.supabase_insertar("n8n_escalaciones", {
            "sesion": sesion, "prioridad": prioridad, "resumen_para_asesor": resumen[:600],
            "intencion": "asesoria_profesional"})
    except servicios.ServicioError as e:
        servicios.avisar_asesor(f"⚠️ ContaBot no pudo guardar una escalación (sesión {sesion}): {e}\nCaso: {resumen}")
        return ("ERROR_SERVICIO: no se pudo guardar la escalación, pero el asesor ya fue avisado. "
                "Dile al prospecto que un contador lo contactará y pide su nombre y correo si no los tienes.")
    aviso = servicios.avisar_asesor(f"📌 Nueva escalación ({prioridad}) · sesión {sesion}\n{resumen}")
    return f"OK: escalación #{fila.get('id', '?')} guardada (prioridad {prioridad}); aviso al asesor: {aviso}."


# ---------------- Acciones que SOLO ejecuta el código después de la aprobación humana ----------------
@tool
def registrar_prospecto(solicitud_id: str, sesion: str, nombre: str, correo: str, tipo_persona: str,
                        servicio: str, resumen: str = "") -> str:
    """Registra al prospecto aprobado en la tabla n8n_prospectos (upsert por solicitud_id).
    Solo la llama el nodo registrar del grafo, después de que el asesor aprueba."""
    fila = servicios.supabase_insertar("n8n_prospectos", {
        "solicitud_id": solicitud_id, "sesion": sesion, "nombre": nombre, "correo": correo,
        "tipo_persona": tipo_persona, "servicio": servicio, "resumen": resumen[:600], "estado": "aprobado",
    }, conflicto="solicitud_id")
    return f"OK: prospecto registrado (id {fila.get('id', '?')})."


@tool
def enviar_bienvenida(nombre: str, correo: str, servicio: str) -> str:
    """Envía el correo de bienvenida al prospecto aprobado. Solo la llama el código tras aprobar."""
    cuerpo = (f"Hola, {nombre}:\n\nGracias por escribir a Contadores Demo. Un asesor revisó tu solicitud de "
              f"{servicio} y te contactará en las próximas 24 horas hábiles.\n\n"
              "Recuerda: nunca te pediremos por correo o chat tus contraseñas del SAT, tu e.firma ni datos bancarios.\n\n"
              f"Contadores Demo · {datetime.now():%d/%m/%Y}")
    return servicios.enviar_correo(correo, "Bienvenido a Contadores Demo", cuerpo)


HERRAMIENTAS_CAPTURA = [solicitar_aprobacion]
HERRAMIENTAS_ESCALAMIENTO = [registrar_escalacion]
