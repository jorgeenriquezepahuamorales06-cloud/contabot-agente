-- ContaBot U4 · permisos mínimos para el agente (SQL Editor -> New query -> Run).
-- Antes: el agente usaba la llave secreta (service_role), que se salta el RLS y puede leer,
-- cambiar y borrar TODAS las tablas. Ahora usa la llave pública (publishable/anon) y una clave
-- propia, y lo único que puede hacer es llamar estas 3 funciones, que solo insertan.
--
-- Qué puede hacer cada credencial después de este script:
--   llave pública sola (también la tiene el servidor MCP) -> leer la FAQ activa. Nada más.
--   llave pública + clave del agente -> insertar en n8n_prospectos, n8n_escalaciones y bitacora
--                                       por estas funciones. No puede leer, actualizar ni borrar.

-- 1) Esquema privado (no se publica en la API REST) con el hash de la clave del agente.
create schema if not exists privado;
revoke all on schema privado from public, anon, authenticated;

create table if not exists privado.clave_agente (
  id int primary key default 1 check (id = 1),
  hash text not null                                      -- sha256 de SUPABASE_AGENTE_CLAVE, nunca la clave
);
revoke all on privado.clave_agente from public, anon, authenticated;

-- Pega aquí el hash que te dio el script (no la clave) y corre:
-- insert into privado.clave_agente (id, hash) values (1, 'PEGA_EL_HASH')
--   on conflict (id) do update set hash = excluded.hash;

create or replace function privado.validar_agente(p_clave text) returns void
language plpgsql security definer set search_path = '' as $$
begin
  if p_clave is null or encode(sha256(convert_to(p_clave, 'UTF8')), 'hex')
       is distinct from (select hash from privado.clave_agente where id = 1) then
    raise exception 'clave de agente inválida' using errcode = '42501';
  end if;
end $$;
revoke all on function privado.validar_agente(text) from public, anon, authenticated;

-- 2) Las 3 únicas operaciones del agente.
create or replace function public.agente_registrar_prospecto(
  p_clave text, p_solicitud_id text, p_sesion text, p_nombre text, p_correo text,
  p_tipo_persona text, p_servicio text, p_resumen text default '')
returns bigint language plpgsql security definer set search_path = '' as $$
declare v_id bigint;
begin
  perform privado.validar_agente(p_clave);
  insert into public.n8n_prospectos (solicitud_id, sesion, nombre, correo, tipo_persona, servicio, resumen, estado)
  values (left(p_solicitud_id, 80), left(p_sesion, 120), left(p_nombre, 120), left(p_correo, 160),
          left(p_tipo_persona, 40), left(p_servicio, 160), left(p_resumen, 600), 'aprobado')
  on conflict (solicitud_id) do update set                 -- idempotencia: un reintento no duplica
    nombre = excluded.nombre, correo = excluded.correo, tipo_persona = excluded.tipo_persona,
    servicio = excluded.servicio, resumen = excluded.resumen
  returning id into v_id;
  return v_id;
end $$;

create or replace function public.agente_registrar_escalacion(
  p_clave text, p_sesion text, p_prioridad text, p_resumen text, p_intencion text default 'asesoria_profesional')
returns bigint language plpgsql security definer set search_path = '' as $$
declare v_id bigint;
begin
  perform privado.validar_agente(p_clave);
  insert into public.n8n_escalaciones (sesion, prioridad, resumen_para_asesor, intencion)
  values (left(p_sesion, 120),
          case when p_prioridad in ('alta', 'media', 'baja') then p_prioridad else 'media' end,
          left(p_resumen, 600), left(p_intencion, 60))
  returning id into v_id;
  return v_id;
end $$;

create or replace function public.agente_bitacora(p_clave text, p_sesion text, p_tipo text, p_detalle text)
returns bigint language plpgsql security definer set search_path = '' as $$
declare v_id bigint;
begin
  perform privado.validar_agente(p_clave);
  insert into public.bitacora (sesion, tipo, detalle)
  values (left(p_sesion, 120), left(p_tipo, 60), left(p_detalle, 500))
  returning id into v_id;
  return v_id;
end $$;

-- 3) Solo la llave pública (rol anon) puede ejecutar las funciones; nadie más por defecto.
revoke all on function public.agente_registrar_prospecto(text, text, text, text, text, text, text, text) from public, authenticated;
revoke all on function public.agente_registrar_escalacion(text, text, text, text, text) from public, authenticated;
revoke all on function public.agente_bitacora(text, text, text, text) from public, authenticated;
grant execute on function public.agente_registrar_prospecto(text, text, text, text, text, text, text, text) to anon;
grant execute on function public.agente_registrar_escalacion(text, text, text, text, text) to anon;
grant execute on function public.agente_bitacora(text, text, text, text) to anon;

-- 4) Sin acceso directo a las tablas con la llave pública (el RLS ya lo impedía; esto lo deja explícito).
revoke all on public.n8n_prospectos, public.n8n_escalaciones, public.bitacora from anon, authenticated;
