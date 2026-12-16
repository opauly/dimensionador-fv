-- Verificación de la Etapa 1 (solo lectura; sin contenido de filas)

-- 1) Esperado tras 1a: rls_off = 0 en public
select count(*) filter (where relrowsecurity) rls_on, count(*) filter (where not relrowsecurity) rls_off
from pg_class c join pg_namespace n on n.oid=c.relnamespace
where n.nspname='public' and c.relkind in ('r','p');

-- 2) Esperado tras 1b: anon_any = 0, auth_any = 0
select count(*) filter (where has_table_privilege('anon', c.oid,'SELECT,INSERT,UPDATE,DELETE')) anon_any,
       count(*) filter (where has_table_privilege('authenticated', c.oid,'SELECT,INSERT,UPDATE,DELETE')) auth_any,
       count(*) filter (where has_table_privilege('service_role', c.oid,'SELECT,INSERT,UPDATE,DELETE')) service_ok
from pg_class c join pg_namespace n on n.oid=c.relnamespace
where n.nspname='public' and c.relkind in ('r','p');

-- 3) Esperado tras 1c: solo website_stats() con anon_exec = true
select p.oid::regprocedure::text fn, p.prosecdef definer,
       has_function_privilege('anon',p.oid,'EXECUTE') anon_exec,
       has_function_privilege('service_role',p.oid,'EXECUTE') service_exec
from pg_proc p join pg_namespace n on n.oid=p.pronamespace
where n.nspname='public' and p.prokind='f' order by 1;

-- 4) website_stats() sigue funcionando como anon (devuelve solo totales)
begin; set local role anon; select public.website_stats() is not null as website_stats_ok; rollback;

-- 5) Esperado tras 1d/1e: defaults sin anon/authenticated y event trigger activo
select defaclobjtype, defaclacl::text from pg_default_acl
where defaclrole='postgres'::regrole and defaclnamespace='public'::regnamespace;
select evtname, evtenabled from pg_event_trigger where evtname='rls_auto_enable';
