-- =====================================================================
-- SEGURIDAD · ETAPA 1 · schema `public`   (PREPARADO, NO APLICADO)
-- Proyecto Supabase: Solar Design Tool (qqorjwnlawhlmrmxxgdb)
--
-- Se aplica como 5 migraciones separadas, en este orden, y se verifica
-- (stage1_verify.sql) después de cada una. Cada bloque tiene su reversa
-- en stage1_rollback.sql con el mismo número.
--
-- Por qué es seguro para la app (logs de la API, últimas 24 h):
--   · Flask/Dimensionador y vrm-monitor usan la llave sb_secret_ (rol
--     service_role): ignora RLS, no se ve afectada.
--   · Cero llamadas con rol `authenticated`.
--   · Único uso de `anon` fuera de monitoring: la función website_stats()
--     (SECURITY DEFINER, no se toca).
--   · Node-RED (anon) escribe solo en el schema `monitoring`: no se toca
--     en esta etapa.
-- No se borra ni se modifica ningún dato.
-- =====================================================================


-- ---------------------------------------------------------------------
-- 1a · Activar RLS en todas las tablas de `public` que no la tienen
--      (38 tablas hoy). Sin políticas = nadie con anon/authenticated
--      puede leer ni escribir. service_role y el dueño (postgres)
--      siguen igual.
-- ---------------------------------------------------------------------
DO $$
DECLARE r record;
BEGIN
  FOR r IN
    SELECT c.oid::regclass AS tbl
    FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
    WHERE n.nspname = 'public' AND c.relkind IN ('r','p') AND NOT c.relrowsecurity
  LOOP
    EXECUTE format('ALTER TABLE %s ENABLE ROW LEVEL SECURITY', r.tbl);
  END LOOP;
END $$;


-- ---------------------------------------------------------------------
-- 1b · Quitar permisos de tabla y secuencia a anon y authenticated
--      en `public` (segunda capa, por si alguien apaga RLS por error).
--      service_role conserva todo.
-- ---------------------------------------------------------------------
REVOKE ALL ON ALL TABLES    IN SCHEMA public FROM anon, authenticated;
REVOKE ALL ON ALL SEQUENCES IN SCHEMA public FROM anon, authenticated;


-- ---------------------------------------------------------------------
-- 1c · Funciones de `public`
--      · promote_prospect_to_client, get_property_maintenance_status,
--        auto_create_site_property: sin EXECUTE para anon/authenticated/
--        PUBLIC (la app las llama con service_role).
--      · website_stats(): NO SE TOCA (sigue ejecutable por anon).
--      · auto_create_site_property pasa a SECURITY DEFINER: es el trigger
--        de monitoring.sites que inserta en public.site_properties. Sin
--        esto, un Cerbo nuevo que se registre con anon fallaría al
--        perder el permiso de 1b.
-- ---------------------------------------------------------------------
REVOKE EXECUTE ON FUNCTION public.promote_prospect_to_client(uuid)        FROM PUBLIC, anon, authenticated;
REVOKE EXECUTE ON FUNCTION public.get_property_maintenance_status(uuid)   FROM PUBLIC, anon, authenticated;
REVOKE EXECUTE ON FUNCTION public.auto_create_site_property()             FROM PUBLIC, anon, authenticated;

ALTER FUNCTION public.auto_create_site_property()
  SECURITY DEFINER SET search_path = pg_catalog, public;


-- ---------------------------------------------------------------------
-- 1d · Tablas y funciones NUEVAS ya no nacen abiertas para anon
--      (hoy cada tabla creada, p. ej. las fin_*, recibe CRUD para anon).
--      Aplica a objetos creados por el rol postgres (migraciones y SQL
--      editor). service_role y postgres conservan sus permisos.
-- ---------------------------------------------------------------------
ALTER DEFAULT PRIVILEGES FOR ROLE postgres IN SCHEMA public REVOKE ALL ON TABLES    FROM anon, authenticated;
ALTER DEFAULT PRIVILEGES FOR ROLE postgres IN SCHEMA public REVOKE ALL ON SEQUENCES FROM anon, authenticated;
ALTER DEFAULT PRIVILEGES FOR ROLE postgres IN SCHEMA public REVOKE EXECUTE ON FUNCTIONS FROM PUBLIC, anon, authenticated;
-- Nota: los defaults del rol supabase_admin en public no se pueden
-- cambiar desde postgres; solo importan si algo crea tablas como
-- supabase_admin (no es el caso de esta app).


-- ---------------------------------------------------------------------
-- 1e · Tabla nueva en `public` => RLS activado automáticamente
--      (evento DDL). Evita que una migración futura, de esta sesión o
--      de la otra, reabra el problema.
-- ---------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.rls_auto_enable()
RETURNS event_trigger
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog
AS $$
DECLARE cmd record;
BEGIN
  FOR cmd IN
    SELECT * FROM pg_event_trigger_ddl_commands()
    WHERE command_tag IN ('CREATE TABLE','CREATE TABLE AS','SELECT INTO')
      AND object_type IN ('table','partitioned table')
  LOOP
    IF cmd.schema_name = 'public' THEN
      BEGIN
        EXECUTE format('ALTER TABLE IF EXISTS %s ENABLE ROW LEVEL SECURITY', cmd.object_identity);
      EXCEPTION WHEN OTHERS THEN
        RAISE LOG 'rls_auto_enable: no se pudo activar RLS en %', cmd.object_identity;
      END;
    END IF;
  END LOOP;
END $$;

REVOKE EXECUTE ON FUNCTION public.rls_auto_enable() FROM PUBLIC, anon, authenticated;

DROP EVENT TRIGGER IF EXISTS rls_auto_enable;
CREATE EVENT TRIGGER rls_auto_enable
  ON ddl_command_end
  WHEN TAG IN ('CREATE TABLE','CREATE TABLE AS','SELECT INTO')
  EXECUTE FUNCTION public.rls_auto_enable();
