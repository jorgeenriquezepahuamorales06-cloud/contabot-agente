# Arquitectura de ContaBot (U4)

Pega cada bloque en [mermaid.live](https://mermaid.live) para exportarlo como imagen (Figura 3 del reporte).
El grafo **generado desde el código** está en `docs/grafo.png` (Figura 4): los nombres coinciden 1 a 1.

## Sistema actual (manual)

```mermaid
flowchart LR
    P[Prospecto] -->|correo / WhatsApp| R[Recepción lee y contesta a mano]
    R --> H[Copia datos a una hoja]
    H --> A[Escribe al asesor]
    A --> S[Asesor da seguimiento]
    D1>"Dolor: 273 s por prospecto"] -.- R
    D2>"Dolor: 0 de 5 con tipo de persona<br/>y errores de captura"] -.- H
```

## Sistema propuesto (agente en código)

```mermaid
flowchart TB
    U[Prospecto<br/>chat web] --> E

    subgraph Agente["ContaBot · LangGraph (runner.py)"]
        E[entrada<br/>guardrails de entrada:<br/>kill-switch, vacío, límite de uso,<br/>filtro PII, filtro de inyección]
        C{{clasificar<br/>Gemini Flash-Lite<br/>intención + confianza}}
        F[respuesta_fija<br/>sin IA]
        AF[agente_faq]
        AC[agente_captura]
        AE[agente_escalamiento]
        T[herramientas<br/>GuardedToolNode:<br/>lista blanca + filtro de resultados]
        S[salida<br/>máscara de datos]
        AP[/"aprobacion<br/>interrupt()"/]
        RG[registrar]
        NR[notificar_rechazo]
        E -->|bloqueado| S
        E --> C
        C -->|faq| AF
        C -->|prospecto| AC
        C -->|asesoría o confianza < 0.35| AE
        C -->|engaño / fuera de alcance| F
        AF <--> T
        AC <--> T
        AE <--> T
        AF --> S
        AC --> S
        AE --> S
        F --> S
        S -->|solicitud por aprobar| AP
        AP -->|aprobar| RG
        AP -->|rechazar| NR
    end

    subgraph Memoria["Memoria"]
        CK[(Checkpointer SQLite<br/>corto plazo: conversación<br/>y pausa de aprobación)]
        ST[(Store SQLite<br/>largo plazo: solicitudes<br/>previas por correo)]
        AU[(Auditoría CSV<br/>enmascarada)]
    end

    ASESOR[Asesor<br/>panel web] -->|"Aprobar / Rechazar<br/>Command(resume)"| AP

    T == "MCP · streamable HTTP + token" ==> MCP[Servidor MCP en línea<br/>Render: buscar_faq, listar_temas]
    MCP -->|llave anon, RLS solo lectura| FAQ[(Supabase · faq)]
    T -->|REST directo| SB[(Supabase · n8n_escalaciones)]
    RG -->|REST directo, upsert| SP[(Supabase · n8n_prospectos, bitacora)]
    RG -->|SMTP| GM[Gmail · bienvenida]
    T -->|Bot API| TG[Telegram · aviso al asesor]

    Agente -. trazas, etiquetas y metadatos .-> LS[LangSmith]
    Agente --- CK
    Agente --- ST
    Agente --- AU
```
