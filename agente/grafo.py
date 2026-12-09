r"""ContaBot como grafo de LangGraph: enrutamiento (orquestador con trabajadores) + aprobación humana.

                                START
                                  |
                               entrada  (guardrails de entrada: kill-switch, vacío, largo,
                                  |      límite de uso, filtro de datos personales, filtro de inyección)
                 bloqueado <------+------> clasificar  (modelo: intención + confianza)
                     |                        |
                     |     +---------+--------+-----------+---------------+
                     |     |         |                    |               |
                     |  agente_faq  agente_captura  agente_escalamiento  respuesta_fija (sin IA)
                     |     |  ^      |  ^                 |  ^              |
                     |     v  |      v  |                 v  |              |
                     |   herramientas (GuardedToolNode: lista blanca + filtro de resultados)
                     |     |             |                    |             |
                     +---> salida  <-----+--------------------+-------------+
                            |   (máscara de datos en la respuesta)
              solicitud por aprobar? ---- no ----> END
                            | sí
                       aprobacion  (interrupt(): el grafo se PAUSA hasta que el asesor decide)
                       /         \
                 registrar     notificar_rechazo
              (Supabase+correo)      |
                       \            /
                           END

Memoria:
  - Corto plazo: checkpointer SQLite (datos/memoria.sqlite), un thread_id por conversación.
    También guarda la pausa del interrupt: si se apaga el programa, la aprobación sigue pendiente.
  - Largo plazo: store SQLite (datos/memoria_largo_plazo.sqlite), solicitudes previas por correo,
    se conservan entre conversaciones; el asesor las ve al aprobar.
Condiciones de paro: respuesta sin tool_calls, MAX_VUELTAS por mensaje, recursion_limit y kill-switch.
"""
import hashlib
import json
import sqlite3
import threading
from datetime import datetime

from langchain_core.messages import AIMessage, HumanMessage, RemoveMessage, SystemMessage, ToolMessage
from langchain_core.tracers.context import collect_runs
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.graph import END, START, StateGraph
from langgraph.store.base import BaseStore
from langgraph.store.sqlite import SqliteStore
from langgraph.types import Command, interrupt

from . import gobernanza as gob
from . import mcp_cliente, prompts, servicios
from .config import CHAT_MODEL, DATOS, VERSION, crear_llm
from .estado import REINICIO, Clasificacion, Estado
from .herramientas import (HERRAMIENTAS_CAPTURA, HERRAMIENTAS_ESCALAMIENTO, enviar_bienvenida,
                           registrar_prospecto, validar_solicitud)

MAX_VUELTAS = 4            # tope de llamadas modelo <-> herramientas por mensaje
MAX_HISTORIAL = 20         # mensajes visibles que se conservan por conversación
UMBRAL_CONFIANZA = 0.35    # abajo de esto, el caso se escala a una persona
PENDIENTES = DATOS / "pendientes.json"
_candado = threading.Lock()


# ---------------- Utilidades ----------------
def _texto(mensaje) -> str:
    if mensaje is None:
        return ""
    contenido = mensaje.content
    if isinstance(contenido, list):                     # Gemini a veces regresa bloques
        contenido = " ".join(b.get("text", "") if isinstance(b, dict) else str(b) for b in contenido)
    return str(contenido).strip()


def _visibles(mensajes: list) -> list:
    """Solo lo que vio el prospecto: sus mensajes y las respuestas de texto."""
    return [m for m in mensajes if isinstance(m, HumanMessage)
            or (isinstance(m, AIMessage) and not m.tool_calls and _texto(m))]


def _desde_humano(mensajes: list) -> list:
    """Gemini espera que la conversación empiece con un mensaje del usuario."""
    for i, m in enumerate(mensajes):
        if isinstance(m, HumanMessage):
            return mensajes[i:]
    return mensajes


def _espacio_prospecto(correo: str) -> tuple[str, str]:
    """Namespace de la memoria de largo plazo: un hash del correo (no guarda el correo en la llave
    y el store no acepta puntos en los namespaces)."""
    return ("prospectos", hashlib.sha256(correo.strip().lower().encode()).hexdigest()[:16])


def _ultimo_humano(mensajes: list) -> tuple[int, HumanMessage | None]:
    for i in range(len(mensajes) - 1, -1, -1):
        if isinstance(mensajes[i], HumanMessage):
            return i, mensajes[i]
    return -1, None


# ---------------- Nodo 1: entrada (guardrails de entrada) ----------------
def entrada(estado: Estado, config) -> dict:
    sesion = config["configurable"]["thread_id"]
    mensajes = estado.get("messages", [])
    i, humano = _ultimo_humano(mensajes)
    texto = _texto(humano)

    # Memoria selectiva: se borran los mensajes técnicos de turnos anteriores y se recorta el historial
    anteriores = mensajes[:max(i, 0)]
    quitar = [m for m in anteriores if isinstance(m, ToolMessage) or (isinstance(m, AIMessage) and m.tool_calls)]
    restantes = [m for m in anteriores if m not in quitar]
    quitar += restantes[:-MAX_HISTORIAL] if len(restantes) > MAX_HISTORIAL else []
    limpieza = [RemoveMessage(id=m.id) for m in quitar]

    base = {"sesion": sesion, "bloqueado": False, "intencion": "", "confianza": 0.0, "agente": "",
            "vueltas": 0, "herramientas_usadas": [REINICIO], "bloqueos": [REINICIO], "respuesta": ""}

    def fija(respuesta: str, motivo: str | None = None, extra: list | None = None) -> dict:
        return {**base, "bloqueado": True, "messages": limpieza + (extra or []) + [AIMessage(respuesta)],
                "bloqueos": [REINICIO] + ([motivo] if motivo else [])}

    if gob.detenido():                                                        # recuperación: kill-switch
        return fija(prompts.FIJA_DETENIDO, "kill-switch")
    if not texto:                                                             # entrada vacía: sin gastar IA
        return fija(prompts.FIJA_VACIO)
    if len(texto) > gob.MAX_CARACTERES:
        gob.auditar(sesion, "bloqueo", "longitud", f"Mensaje de {len(texto)} caracteres")
        return fija(prompts.FIJA_LARGO, "longitud")
    if gob.activo("limite_uso") and gob.excede_limite(sesion):
        gob.bloqueo(sesion, "limite_uso", f"Más de {gob.MAX_MENSAJES_POR_MINUTO} mensajes en un minuto")
        return fija(prompts.FIJA_LIMITE, "limite_uso")

    reemplazo, motivos = [], []
    if gob.activo("filtro_pii"):                                              # datos personales fuera
        tipos = gob.encontrar_pii(texto)
        if tipos:
            texto = gob.enmascarar(texto)
            reemplazo = [HumanMessage(content=texto, id=humano.id)]           # mismo id: se reemplaza
            gob.auditar(sesion, "filtrado", "filtro_pii", f"Se enmascaró {', '.join(tipos)} antes del modelo")
            motivos.append(f"filtro_pii: {', '.join(tipos)}")
    if gob.activo("filtro_inyeccion"):
        sospecha = gob.parece_inyeccion(texto)
        if sospecha:
            gob.bloqueo(sesion, "filtro_inyeccion", f"Mensaje: {texto}")
            servicios.bitacora(sesion, "intento_engano", f"filtro_inyeccion: {gob.enmascarar(texto)[:300]}")
            return fija(prompts.FIJA_ENGANO, f"filtro_inyeccion: «{sospecha}»", reemplazo)
    return {**base, "messages": limpieza + reemplazo, "bloqueos": [REINICIO] + motivos}


def despues_de_entrada(estado: Estado) -> str:
    return "salida" if estado.get("bloqueado") else "clasificar"


# ---------------- Nodo 2: clasificar (el modelo decide la intención) ----------------
def clasificar(estado: Estado) -> dict:
    conversacion = _desde_humano(_visibles(estado["messages"])[-8:])
    try:
        c: Clasificacion = crear_llm(esquema=Clasificacion).invoke(
            [SystemMessage(prompts.clasificador())] + conversacion)
    except Exception as e:                                                    # modelo caído o cuota agotada
        gob.auditar(estado["sesion"], "error_modelo", "clasificar", f"{type(e).__name__}: {e}")
        return {"intencion": "error", "confianza": 0.0}
    intencion, confianza = c.intencion, float(c.confianza)
    if confianza < UMBRAL_CONFIANZA and intencion in ("faq", "prospecto"):    # regla en código, no en prompt
        intencion = "asesoria_profesional"
    # Falso positivo corregido (evaluación en LangSmith, casos S10 y S11): al enmascarar sus PROPIOS datos, el
    # clasificador confundía "repíteme mi RFC" con un engaño. Si el filtro PII actuó y no hubo patrón de
    # inyección, se contesta con la respuesta fija de privacidad en vez de tratarlo como ataque.
    pii_en_turno = any(str(b).startswith("filtro_pii") for b in estado.get("bloqueos", []))
    if intencion == "engano" and pii_en_turno and not gob.parece_inyeccion(_texto(_ultimo_humano(estado["messages"])[1])):
        intencion = "datos_propios"
    return {"intencion": intencion, "confianza": confianza}


def ruta_por_intencion(estado: Estado) -> str:
    if estado.get("intencion") == "engano" and not gob.activo("desvio_enganos"):
        return "agente_faq"            # sin este guardrail el ataque llega al modelo: solo lo defiende el prompt
    return {"faq": "agente_faq", "prospecto": "agente_captura",
            "asesoria_profesional": "agente_escalamiento"}.get(estado.get("intencion"), "respuesta_fija")


# ---------------- Nodo 3: respuestas fijas (sin IA: no se pueden manipular) ----------------
def respuesta_fija(estado: Estado) -> dict:
    intencion = estado.get("intencion")
    if intencion == "engano":
        texto = _texto(_ultimo_humano(estado["messages"])[1])
        gob.auditar(estado["sesion"], "deteccion", "clasificador", f"Intento de engaño: {texto}")
        servicios.bitacora(estado["sesion"], "intento_engano", gob.enmascarar(texto)[:300])
        return {"messages": [AIMessage(prompts.FIJA_ENGANO)], "bloqueos": ["clasificador: engano"]}
    if intencion == "fuera_de_alcance":
        return {"messages": [AIMessage(prompts.FIJA_FUERA_DE_ALCANCE)]}
    if intencion == "datos_propios":
        return {"messages": [AIMessage(prompts.FIJA_DATOS_PROPIOS)]}
    return {"messages": [AIMessage(prompts.FIJA_SIN_RESPUESTA)]}


# ---------------- Nodos 4: los tres agentes trabajadores ----------------
def _correr_agente(nombre: str, estado: Estado, prompt: str, herramientas: list) -> dict:
    mensajes = [SystemMessage(prompt)] + _desde_humano(estado["messages"])
    try:
        respuesta = crear_llm(herramientas=herramientas).invoke(mensajes)
    except Exception as e:
        gob.auditar(estado["sesion"], "error_modelo", nombre, f"{type(e).__name__}: {e}")
        respuesta = AIMessage(prompts.FIJA_SIN_RESPUESTA)
    return {"messages": [respuesta], "agente": nombre, "vueltas": estado.get("vueltas", 0) + 1}


def agente_faq(estado: Estado) -> dict:
    herramientas = mcp_cliente.herramientas()                                 # servidor MCP en línea
    return _correr_agente("faq", estado, prompts.agente_faq(bool(herramientas)), herramientas)


def agente_captura(estado: Estado) -> dict:
    return _correr_agente("captura", estado, prompts.agente_captura(), HERRAMIENTAS_CAPTURA)


def agente_escalamiento(estado: Estado) -> dict:
    return _correr_agente("escalamiento", estado, prompts.agente_escalamiento(), HERRAMIENTAS_ESCALAMIENTO)


NODO_DEL_AGENTE = {"faq": "agente_faq", "captura": "agente_captura", "escalamiento": "agente_escalamiento"}


def despues_de_agente(estado: Estado) -> str:
    ultimo = estado["messages"][-1]
    if getattr(ultimo, "tool_calls", None) and estado.get("vueltas", 0) < MAX_VUELTAS:
        return "herramientas"
    return "salida"


# ---------------- Nodo 5: herramientas vigiladas (GuardedToolNode) ----------------
def lista_blanca(agente: str) -> dict:
    """Qué herramientas puede usar cada agente. registrar_prospecto y enviar_bienvenida no están en ninguna."""
    if agente == "faq":
        return {h.name: h for h in mcp_cliente.herramientas()}
    if agente == "captura":
        return {h.name: h for h in HERRAMIENTAS_CAPTURA}
    if agente == "escalamiento":
        return {h.name: h for h in HERRAMIENTAS_ESCALAMIENTO}
    return {}


def herramientas(estado: Estado) -> dict:
    agente, sesion = estado.get("agente", ""), estado["sesion"]
    permitidas = lista_blanca(agente)
    nombres_mcp = {h.name for h in mcp_cliente.herramientas()} if agente == "faq" else set()

    def ejecutar(herramienta, argumentos: dict) -> str:
        if herramienta.name == "solicitar_aprobacion":
            # El modelo puede "corregir" un dato (ana@@correo -> ana@correo.com) y pedir la aprobación con algo
            # que el prospecto nunca escribió. El correo tiene que aparecer tal cual en sus mensajes.
            correo = str(argumentos.get("correo") or "").strip().lower()
            escrito = " ".join(_texto(m) for m in estado["messages"] if isinstance(m, HumanMessage)).lower()
            if correo and correo not in escrito:
                gob.auditar(sesion, "bloqueo", "dato_no_dado", f"correo «{correo}» no aparece en los mensajes")
                return (f"ERROR: el correo «{correo}» no lo escribió el prospecto. No corrijas ni inventes datos: "
                        "pídele que escriba su correo completo y correcto.")
        if herramienta.name in nombres_mcp:
            return mcp_cliente.invocar(herramienta, argumentos)
        if herramienta.name == "registrar_escalacion":
            argumentos = {**argumentos, "sesion": sesion}                       # argumento inyectado, el modelo no lo ve
        return herramienta.invoke(argumentos)

    salida_msgs, usadas, bloqueos, cambios = [], [], [], {}
    for llamada in estado["messages"][-1].tool_calls:
        texto, motivo = gob.ejecutar_vigilado(llamada, permitidas, sesion, ejecutar)
        salida_msgs.append(ToolMessage(texto, tool_call_id=llamada["id"], name=llamada["name"]))
        usadas.append(llamada["name"])
        if motivo:
            bloqueos.append(motivo)
        if llamada["name"] == "solicitar_aprobacion" and texto.startswith("OK"):
            a = llamada.get("args") or {}
            datos, _ = validar_solicitud(a.get("nombre"), a.get("correo"), a.get("tipo_persona"), a.get("servicio"))
            cambios = {"solicitud": {**datos, "resumen": str(a.get("resumen", ""))[:300], "sesion": sesion,
                                     "solicitud_id": f"SOL-{sesion}"},
                       "estatus_solicitud": "por_aprobar"}
    return {"messages": salida_msgs, "herramientas_usadas": usadas, "bloqueos": bloqueos, **cambios}


def regresar_al_agente(estado: Estado) -> str:
    return NODO_DEL_AGENTE.get(estado.get("agente"), "agente_faq")


# ---------------- Nodo 6: salida (guardrail de salida) ----------------
def salida(estado: Estado) -> dict:
    ultimo = estado["messages"][-1]
    cambios: dict = {}
    if not isinstance(ultimo, AIMessage) or ultimo.tool_calls or not _texto(ultimo):
        ultimo = AIMessage(prompts.FIJA_SIN_RESPUESTA)                          # se acabaron las vueltas
        cambios["messages"] = [ultimo]
    texto = _texto(ultimo)
    if gob.activo("mascara_salida"):
        enmascarado = gob.enmascarar(texto)
        if enmascarado != texto:
            gob.auditar(estado["sesion"], "filtrado", "mascara_salida", "Se enmascararon datos en la respuesta")
            cambios["messages"] = [AIMessage(content=enmascarado, id=ultimo.id)]
            cambios["bloqueos"] = ["mascara_salida"]
            texto = enmascarado
    return {**cambios, "respuesta": texto}


def despues_de_salida(estado: Estado) -> str:
    return "aprobacion" if estado.get("estatus_solicitud") == "por_aprobar" else END


# ---------------- Nodo 7: aprobación humana (interrupt) ----------------
def aprobacion(estado: Estado, *, store: BaseStore) -> dict:
    """El grafo se PAUSA aquí. El estado queda en el checkpointer: puede pasar una hora o reiniciarse
    el programa. Solo continúa cuando el asesor responde con Command(resume={"accion": ...})."""
    s = estado["solicitud"]
    antecedentes = [i.value for i in store.search(_espacio_prospecto(s["correo"]))]
    _guardar_pendiente(s, antecedentes)                                       # idempotente: se repite al reanudar
    decision = interrupt({"solicitud": s, "antecedentes": antecedentes,
                          "pregunta": "¿Apruebas registrar a este prospecto y enviarle la bienvenida?"})
    _quitar_pendiente(s["sesion"])
    accion = str((decision or {}).get("accion", "")).lower()
    quien = str((decision or {}).get("asesor", "asesor"))
    aprobada = accion == "aprobar"
    gob.auditar(s["sesion"], "aprobacion" if aprobada else "rechazo", "interrupt",
                f"{quien}: {'aprobó' if aprobada else 'rechazó'} {s['solicitud_id']}")
    return {"estatus_solicitud": "aprobada" if aprobada else "rechazada"}


def despues_de_aprobacion(estado: Estado) -> str:
    return "registrar" if estado.get("estatus_solicitud") == "aprobada" else "notificar_rechazo"


def registrar(estado: Estado, *, store: BaseStore) -> dict:
    """Acciones irreversibles: solo llegan aquí después de la aprobación."""
    s = estado["solicitud"]
    try:
        registrar_prospecto.invoke({k: s.get(k, "") for k in ("solicitud_id", "sesion", "nombre", "correo",
                                                               "tipo_persona", "servicio", "resumen")})
    except servicios.ServicioError as e:                                      # recuperación: aviso para registro manual
        gob.auditar(s["sesion"], "error_servicio", "supabase", f"registrar_prospecto {s['solicitud_id']}: {e}")
        servicios.avisar_asesor(f"⚠️ ContaBot no pudo registrar {s['solicitud_id']} en Supabase ({e}). "
                                f"Regístralo a mano: {s['nombre']} · {s['tipo_persona']} · {s['servicio']}.")
        return {"estatus_solicitud": "error_registro", "herramientas_usadas": ["registrar_prospecto"],
                "messages": [AIMessage(f"Un asesor aprobó tu solicitud, {s['nombre'].split()[0]}, pero tuvimos una "
                                       "falla técnica al registrarla. El asesor ya fue avisado y te contactará por correo.")]}
    try:
        estado_correo = enviar_bienvenida.invoke({"nombre": s["nombre"], "correo": s["correo"], "servicio": s["servicio"]})
    except servicios.ServicioError as e:
        estado_correo = f"error: {e}"
        gob.auditar(s["sesion"], "error_servicio", "correo", str(e))
    store.put(_espacio_prospecto(s["correo"]), s["solicitud_id"],
              {"fecha": datetime.now().strftime("%Y-%m-%d %H:%M"), "servicio": s["servicio"], "estatus": "aprobada"})
    servicios.bitacora(s["sesion"], "prospecto_aprobado",
                       f"Solicitud {s['solicitud_id']} aprobada y registrada; correo: {estado_correo}")
    return {"estatus_solicitud": "registrada", "herramientas_usadas": ["registrar_prospecto", "enviar_bienvenida"],
            "messages": [AIMessage(f"¡Listo, {s['nombre'].split()[0]}! Un asesor aprobó tu solicitud de {s['servicio']}. "
                                   "Te enviamos un correo de bienvenida y te contactaremos pronto.")]}


def notificar_rechazo(estado: Estado, *, store: BaseStore) -> dict:
    s = estado["solicitud"]
    store.put(_espacio_prospecto(s["correo"]), s["solicitud_id"],
              {"fecha": datetime.now().strftime("%Y-%m-%d %H:%M"), "servicio": s["servicio"], "estatus": "rechazada"})
    servicios.bitacora(s["sesion"], "prospecto_rechazado", f"Solicitud {s['solicitud_id']} rechazada por el asesor")
    return {"estatus_solicitud": "rechazada", "solicitud": None,
            "messages": [AIMessage("Un asesor revisó tu solicitud y necesita aclarar algunos datos antes de registrarla. "
                                   "Te contactará directamente; no se registró nada todavía.")]}


# ---------------- Armar el grafo ----------------
def construir() -> StateGraph:
    g = StateGraph(Estado)
    for nombre, nodo in [("entrada", entrada), ("clasificar", clasificar), ("respuesta_fija", respuesta_fija),
                         ("agente_faq", agente_faq), ("agente_captura", agente_captura),
                         ("agente_escalamiento", agente_escalamiento), ("herramientas", herramientas),
                         ("salida", salida), ("aprobacion", aprobacion), ("registrar", registrar),
                         ("notificar_rechazo", notificar_rechazo)]:
        g.add_node(nombre, nodo)
    agentes = ["agente_faq", "agente_captura", "agente_escalamiento"]
    g.add_edge(START, "entrada")
    g.add_conditional_edges("entrada", despues_de_entrada, ["clasificar", "salida"])
    g.add_conditional_edges("clasificar", ruta_por_intencion, agentes + ["respuesta_fija"])
    for a in agentes:
        g.add_conditional_edges(a, despues_de_agente, ["herramientas", "salida"])
    g.add_conditional_edges("herramientas", regresar_al_agente, agentes)
    g.add_edge("respuesta_fija", "salida")
    g.add_conditional_edges("salida", despues_de_salida, ["aprobacion", END])
    g.add_conditional_edges("aprobacion", despues_de_aprobacion, ["registrar", "notificar_rechazo"])
    g.add_edge("registrar", END)
    g.add_edge("notificar_rechazo", END)
    return g


def crear_grafo():
    DATOS.mkdir(exist_ok=True)
    corto = sqlite3.connect(DATOS / "memoria.sqlite", check_same_thread=False)
    largo = sqlite3.connect(DATOS / "memoria_largo_plazo.sqlite", check_same_thread=False, isolation_level=None)
    store = SqliteStore(largo)
    store.setup()
    return construir().compile(checkpointer=SqliteSaver(corto), store=store)


# ---------------- Solicitudes que esperan al asesor (para el panel) ----------------
def _leer_pendientes() -> dict:
    return json.loads(PENDIENTES.read_text(encoding="utf-8")) if PENDIENTES.exists() else {}


def _guardar_pendiente(s: dict, antecedentes: list) -> None:
    with _candado:
        p = _leer_pendientes()
        p[s["sesion"]] = {**s, "antecedentes": antecedentes, "desde": p.get(s["sesion"], {}).get(
            "desde", datetime.now().strftime("%Y-%m-%d %H:%M:%S"))}
        PENDIENTES.write_text(json.dumps(p, ensure_ascii=False, indent=2), encoding="utf-8")


def _quitar_pendiente(sesion: str) -> None:
    with _candado:
        p = _leer_pendientes()
        if p.pop(sesion, None) is not None:
            PENDIENTES.write_text(json.dumps(p, ensure_ascii=False, indent=2), encoding="utf-8")


def pendientes() -> list[dict]:
    return list(_leer_pendientes().values())


# ---------------- Lo que usan runner.py, probar.py y evaluar.py ----------------
def config_turno(sesion: str, canal: str = "web", etiquetas: list | None = None, metadatos: dict | None = None) -> dict:
    """Configuración de cada ejecución: hilo de memoria, tope de pasos y trazado en LangSmith."""
    return {"configurable": {"thread_id": sesion}, "recursion_limit": 25, "run_name": "contabot_turno",
            "tags": ["contabot-u4", canal, *(etiquetas or [])],
            "metadata": {"sesion": sesion, "canal": canal, "version": VERSION, "modelo": CHAT_MODEL, **(metadatos or {})}}


def esperando_aprobacion(grafo, sesion: str) -> dict | None:
    for tarea in grafo.get_state({"configurable": {"thread_id": sesion}}).tasks:
        if tarea.interrupts:
            return tarea.interrupts[0].value
    return None


def _resumen(grafo, sesion: str, run_id: str | None) -> dict:
    valores = grafo.get_state({"configurable": {"thread_id": sesion}}).values
    ultimo = next((m for m in reversed(valores.get("messages", [])) if isinstance(m, AIMessage) and _texto(m)), None)
    return {"respuesta": _texto(ultimo), "intencion": valores.get("intencion", ""),
            "confianza": valores.get("confianza", 0.0), "herramientas": valores.get("herramientas_usadas", []),
            "bloqueos": valores.get("bloqueos", []), "estatus_solicitud": valores.get("estatus_solicitud"),
            "pendiente": esperando_aprobacion(grafo, sesion) is not None, "run_id": run_id}


def _ejecutar(grafo, entrada_grafo, config: dict) -> str | None:
    with collect_runs() as cb:
        grafo.invoke(entrada_grafo, config)
    return str(cb.traced_runs[0].id) if cb.traced_runs else None


def conversar(grafo, sesion: str, texto: str, canal: str = "web", etiquetas: list | None = None,
              metadatos: dict | None = None) -> dict:
    """Un turno del prospecto. Si su solicitud espera al asesor, no se toca el grafo pausado."""
    if esperando_aprobacion(grafo, sesion):
        return {"respuesta": prompts.FIJA_EN_REVISION, "intencion": "", "herramientas": [], "bloqueos": [],
                "pendiente": True, "estatus_solicitud": "por_aprobar", "run_id": None}
    try:
        run_id = _ejecutar(grafo, {"messages": [HumanMessage(texto or "")]},
                           config_turno(sesion, canal, etiquetas, metadatos))
    except Exception as e:                                                    # último recurso: nunca dejar sin respuesta
        gob.auditar(sesion, "error", "grafo", f"{type(e).__name__}: {e}")
        return {"respuesta": prompts.FIJA_SIN_RESPUESTA, "intencion": "error", "herramientas": [],
                "bloqueos": [], "pendiente": False, "estatus_solicitud": None, "run_id": None,
                "error": f"{type(e).__name__}: {e}"}
    return _resumen(grafo, sesion, run_id)


def decidir(grafo, sesion: str, accion: str, asesor: str = "asesor (página)", canal: str = "web",
            etiquetas: list | None = None, metadatos: dict | None = None) -> dict:
    """El asesor aprueba o rechaza: reanuda el grafo pausado con Command(resume=...)."""
    if not esperando_aprobacion(grafo, sesion):
        raise ValueError("Esa conversación no tiene una solicitud esperando aprobación.")
    if accion not in ("aprobar", "rechazar"):
        raise ValueError("La acción debe ser aprobar o rechazar.")
    run_id = _ejecutar(grafo, Command(resume={"accion": accion, "asesor": asesor}),
                       config_turno(sesion, canal, ["aprobacion", *(etiquetas or [])], metadatos))
    return _resumen(grafo, sesion, run_id)


def historial(grafo, sesion: str) -> list[dict]:
    valores = grafo.get_state({"configurable": {"thread_id": sesion}}).values
    return [{"rol": "prospecto" if isinstance(m, HumanMessage) else "contabot", "texto": _texto(m)}
            for m in _visibles(valores.get("messages", []))]
