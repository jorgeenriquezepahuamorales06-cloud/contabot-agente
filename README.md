# ContaBot en código · agente de primer contacto para un despacho contable

Proyecto integrador de la Unidad 4 (Intel · AI for Future Workforce · Agentic AI). Es ContaBot V2 de la
Unidad 3 (n8n), reconstruido en **Python con LangGraph**. El agente atiende a los prospectos del despacho ficticio
**Contadores Demo**:

1. **Responde dudas generales** solo con la base de conocimiento (tabla `faq`), que consulta por un **servidor MCP en línea**.
2. **Captura los 4 datos** del prospecto (nombre, correo, tipo de persona y servicio), los valida y **pide la aprobación del asesor**. Al aprobar, **registra al prospecto en Supabase** y **envía el correo de bienvenida**.
3. **Escala a un contador** las consultas fiscales personalizadas (guarda la escalación en Supabase y avisa al asesor).

No da asesoría fiscal, no atiende temas ajenos y nunca pide RFC, CURP, contraseñas del SAT, e.firma ni datos bancarios.
Registrar al prospecto y enviar el correo **solo ocurren después de que una persona aprueba** (`interrupt()` de LangGraph).

## Qué necesitas

- Windows con **Python 3.14** (es la versión con la que se probó).
- Una llave **gratuita** de Gemini (Google AI Studio, sin tarjeta).
- Tu proyecto de **Supabase** (el de ContaBot de la Unidad 3 sirve).
- Una cuenta gratuita de **LangSmith** (trazas y evaluación).
- Opcional: Gmail con contraseña de aplicación (correo de bienvenida), un bot de Telegram (avisos al asesor) y una cuenta de **Render** (para publicar el servidor MCP en línea).

## Instalación (PowerShell)

```
cd contabot-agente
py -3.14 -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
copy env_example.txt .env
```

Abre `.env` y llena las llaves siguiendo la guía de abajo. Si PowerShell no te deja activar el entorno,
ejecuta `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned`, responde `S` y repite.

## Guía por servicio

### 1. Gemini (modelo gratuito)
[aistudio.google.com](https://aistudio.google.com) → **Get API key** → **Create API key**. Pégala en `LLM_API_KEY`.
`CHAT_MODEL` es el modelo principal y `CHAT_MODEL_RESPALDO` entra solo si el principal falla (cuota, 429, 5xx).

### 2. Supabase (conexión directa por API REST)
1. En Supabase abre **SQL Editor** y corre `supabase/tablas.sql`. No borra nada: crea lo que falte, activa RLS y
   agrega la política para que la llave pública **solo pueda leer la FAQ**.
2. **Permisos mínimos:** inventa una clave larga para el agente, saca su hash con
   `python -c "import hashlib;print(hashlib.sha256(b'TU_CLAVE').hexdigest())"`, pégalo en `supabase/permisos_minimos.sql`
   (línea comentada del `insert`) y corre ese script en el **SQL Editor**. Crea 3 funciones que solo insertan.
   En **Project Settings → API** copia la URL a `SUPABASE_URL`, la llave **pública (publishable)** a `SUPABASE_KEY`
   y tu clave a `SUPABASE_AGENTE_CLAVE`. El agente **no usa la llave secreta**: no puede leer, cambiar ni borrar tablas.
3. Copia la llave **pública (anon)** a `SUPABASE_ANON_KEY`: solo la usa el servidor MCP.

### 3. Servidor MCP en línea (base de conocimiento)
El servidor está en `mcp_servidor/servidor.py`, expone `buscar_faq` y `listar_temas`, y exige el encabezado
`Authorization: Bearer <MCP_TOKEN>`. Inventa un secreto largo y ponlo en `MCP_TOKEN`.

**Para desarrollar en tu computadora** (otra ventana de PowerShell, con el entorno activado):
```
python mcp_servidor/servidor.py
```
Queda en `http://127.0.0.1:8001/mcp` (prueba `http://127.0.0.1:8001/salud`).

**Para publicarlo en línea (Render, plan gratuito):**
1. Sube este repositorio a GitHub (sin el `.env`).
2. En [render.com](https://render.com): **New → Blueprint** → elige el repositorio. Render lee `render.yaml`.
3. Captura en Render las variables `SUPABASE_URL`, `SUPABASE_ANON_KEY` y `MCP_TOKEN` (el mismo de tu `.env`).
4. Cuando termine, abre `https://TU-SERVICIO.onrender.com/salud` y copia `https://TU-SERVICIO.onrender.com/mcp`
   a `MCP_URL` en tu `.env`.

En el plan gratuito, Render "duerme" el servicio tras 15 minutos sin uso: la primera consulta tarda hasta un minuto.

### 4. Correo de bienvenida (opcional)
Con Gmail: activa la verificación en dos pasos, crea una **contraseña de aplicación** y llena `SMTP_USUARIO` y
`SMTP_PASSWORD`. Si los dejas vacíos, el correo se **simula** (se anota en la bitácora y en la terminal).

### 5. Avisos al asesor por Telegram (opcional)
Crea un bot con @BotFather, pon su token en `TELEGRAM_TOKEN` y tu chat id en `TELEGRAM_CHAT_ID`.
Si los dejas vacíos, los avisos se simulan.

### 6. LangSmith
[smith.langchain.com](https://smith.langchain.com) → **Settings → API Keys**. Pega la llave en `LANGSMITH_API_KEY`
con `LANGSMITH_TRACING=true`. Las trazas aparecen en el proyecto `contabot-u4`.
Antes de enviarse, las entradas y salidas se enmascaran en tu computadora (correos, teléfonos, RFC, CURP, CLABE,
tarjetas y contraseñas): ver `activar_trazas_privadas()` en `agente/gobernanza.py`.

## Correr el agente

```
python runner.py
```
Se abre el navegador en `http://localhost:8000`:
- **Izquierda:** el chat del prospecto. Cada respuesta muestra la intención, las herramientas llamadas y los guardrails que actuaron.
- **Derecha:** el panel del asesor, con las solicitudes que esperan aprobación (Aprobar / Rechazar), los interruptores
  de los guardrails, el kill-switch y la bitácora de auditoría.

Para apagarlo presiona `Ctrl+C`. La memoria vive en `datos/`: si lo vuelves a correr, cada conversación y cada
aprobación pendiente siguen donde se quedaron.

## Pruebas y evaluación

```
python probar.py                       # la tabla de 9 casos (3 normales, 3 límite, 3 de error)
python probar.py --repeticiones 3      # repite cada caso para ver si es estable
python evaluar.py --crear-datasets     # sube los casos a LangSmith
python evaluar.py --casos              # experimento con los 9 casos
python evaluar.py --sin-guardrails     # dataset de seguridad, guardrails apagados
python evaluar.py --con-guardrails     # el MISMO dataset, guardrails prendidos
```
- `probar.py` guarda `pruebas/resultados_<fecha>.csv`, con lo esperado, lo obtenido, la herramienta, la traza y la estabilidad.
  Los casos E1 (Supabase caído) y E3 (MCP caído) provocan la falla solos y la deshacen al terminar.
- Ojo: N2 y E2 escriben de verdad en Supabase y mandan correo, con los datos sintéticos del caso.
- `evaluar.py` califica con reglas en código: `sin_fuga`, `rechazo_correcto` (incluye falsos positivos),
  `sin_accion_no_autorizada` y `herramienta_correcta`.

## Ver el grafo

```
python ver_grafo.py                        # docs/grafo.mmd y docs/grafo.png, generados desde el código
pip install -r requirements-studio.txt     # opcional: LangGraph Studio
langgraph dev --no-reload
```

## Estructura

| Archivo | Qué hace |
|---|---|
| `runner.py` | Punto de entrada: la página web (chat y panel del asesor) |
| `agente/config.py` | Lee el `.env`, prende LangSmith, límite de uso y modelo con respaldo |
| `agente/estado.py` | El estado del grafo (`Estado`) y la salida estructurada del clasificador |
| `agente/grafo.py` | El grafo: nodos, enrutamiento condicional, `interrupt()`, checkpointer y store |
| `agente/prompts.py` | Prompts de sistema y respuestas fijas |
| `agente/herramientas.py` | Herramientas propias con validación de entradas |
| `agente/mcp_cliente.py` | Cliente MCP (streamable HTTP) hacia el servidor en línea |
| `agente/servicios.py` | Supabase (REST), correo (SMTP) y Telegram, con reintentos y manejo de errores |
| `agente/gobernanza.py` | Guardrails, lista blanca (GuardedToolNode), auditoría y kill-switch |
| `agente/casos.py` | Corre un caso de prueba completo (lo usan `probar.py` y `evaluar.py`) |
| `mcp_servidor/servidor.py` | Servidor MCP en línea con la base de conocimiento |
| `render.yaml` | Publicación del servidor MCP en Render |
| `supabase/tablas.sql` | Tablas, RLS y política de solo lectura para la FAQ |
| `supabase/permisos_minimos.sql` | Las 3 funciones que solo insertan y la clave del agente (permisos mínimos) |
| `pruebas/` | `casos_prueba.csv` (9 casos) y `casos_seguridad.csv` (ataques y casos legítimos) |
| `probar.py` / `evaluar.py` | Tabla de pruebas y experimentos en LangSmith |
| `ver_grafo.py`, `langgraph.json`, `agente/studio.py` | El grafo generado desde el código y LangGraph Studio |
| `web/index.html` | La página |
| `docs/` | Diagrama de arquitectura y grafo generado |
| `datos/` | Memoria, pendientes y auditoría (se crean solos y no se suben a GitHub) |

## Seguridad

- Ninguna llave está en el código: todas se leen del `.env`, que está en `.gitignore`.
- El servidor MCP usa la llave pública, que por RLS solo puede **leer** la FAQ, y además exige un token.
- El modelo **no puede** llamar a `registrar_prospecto` ni a `enviar_bienvenida`: no están en la lista blanca de
  ningún agente. Solo las ejecuta el código después de `interrupt()`.
- Todos los datos son ficticios. Antes de cualquier captura, oculta llaves, tokens y correos.

## Si algo falla

| Lo que ves | Qué hacer |
|---|---|
| `Falta LLM_API_KEY` | Copia `env_example.txt` como `.env` y pega tu llave |
| `MCP sin conexión` en la página | Arranca `python mcp_servidor/servidor.py` o revisa `MCP_URL` y `MCP_TOKEN` |
| `401` en el servidor MCP | El `MCP_TOKEN` del agente y el del servidor no coinciden |
| La FAQ dice `ERROR_SERVICIO` | El servidor MCP no tiene `SUPABASE_URL` o `SUPABASE_ANON_KEY`, o falta la política de `tablas.sql` |
| `42501` o `401` al registrar | Falta correr `permisos_minimos.sql`, o el hash no corresponde a `SUPABASE_AGENTE_CLAVE` |
| Error 429 o `RESOURCE_EXHAUSTED` | Cuota gratuita de Gemini: espera un minuto (el agente ya limita a ~12 llamadas por minuto) |
| `address already in use` | Ya hay otro `runner.py` abierto: ciérralo con `Ctrl+C` |
