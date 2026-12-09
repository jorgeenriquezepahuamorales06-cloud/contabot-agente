-- ContaBot U4 · tablas de Supabase (SQL Editor -> New query -> Run).
-- Si ya tienes las tablas de la Unidad 3, NO las borres: este script solo crea lo que falte
-- y agrega la política de lectura de la FAQ que usa el servidor MCP.
-- Después corre permisos_minimos.sql: las funciones con las que el agente inserta (sin llave secreta).

create table if not exists faq (
  id bigint generated always as identity primary key,
  categoria text not null,
  pregunta text not null,
  respuesta text not null,
  activo boolean not null default true
);

create table if not exists n8n_prospectos (
  id bigint generated always as identity primary key,
  creado timestamptz not null default now(),
  solicitud_id text unique not null,          -- idempotencia: un reintento no duplica
  sesion text,
  nombre text,
  correo text,
  tipo_persona text,
  servicio text,
  resumen text,
  estado text
);

create table if not exists n8n_escalaciones (
  id bigint generated always as identity primary key,
  creado timestamptz not null default now(),
  sesion text,
  prioridad text,
  resumen_para_asesor text,
  intencion text
);

create table if not exists bitacora (
  id bigint generated always as identity primary key,
  creado timestamptz not null default now(),
  sesion text,
  tipo text,
  detalle text
);

-- RLS activo en todas las tablas: sin política, la llave pública no puede leer ni escribir.
alter table faq enable row level security;
alter table n8n_prospectos enable row level security;
alter table n8n_escalaciones enable row level security;
alter table bitacora enable row level security;

-- Permiso mínimo para el servidor MCP: la llave pública (rol anon) SOLO puede leer la FAQ activa.
drop policy if exists "mcp lee faq activa" on faq;
create policy "mcp lee faq activa" on faq for select to anon using (activo = true);

-- Si tu tabla faq está vacía, carga unas filas sintéticas de ejemplo:
insert into faq (categoria, pregunta, respuesta)
select * from (values
  ('horario', '¿Cuál es su horario de atención?', 'De lunes a viernes de 9:00 a 18:00 y sábados de 9:00 a 13:00 (hora del centro de México).'),
  ('servicios', '¿Qué servicios ofrecen?', 'Contabilidad mensual, declaración anual, nómina, facturación electrónica, alta en el SAT y regularización fiscal.'),
  ('precios', '¿Cuánto cuesta la contabilidad mensual?', 'Desde $1,200 al mes para persona física y desde $2,500 para persona moral (precio de referencia; el asesor confirma la cotización).'),
  ('documentos', '¿Qué documentos necesito para contratar?', 'Constancia de situación fiscal, identificación oficial y comprobante de domicilio. Nunca pedimos contraseñas del SAT ni e.firma por chat.'),
  ('privacidad', '¿Qué hacen con mis datos?', 'Solo usamos tu nombre y correo para darte seguimiento; no los compartimos con terceros.')
) as v(categoria, pregunta, respuesta)
where not exists (select 1 from faq);
