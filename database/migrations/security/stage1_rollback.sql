-- =====================================================================
-- REVERSAS · ETAPA 1 (una por migración; ejecutar solo la que haga falta)
-- Dejan el estado exactamente como estaba antes (verificado 2026-12-05).
-- =====================================================================

-- ---- Reversa 1e -----------------------------------------------------
DROP EVENT TRIGGER IF EXISTS rls_auto_enable;
DROP FUNCTION IF EXISTS public.rls_auto_enable();

-- ---- Reversa 1d -----------------------------------------------------
ALTER DEFAULT PRIVILEGES FOR ROLE postgres IN SCHEMA public GRANT ALL ON TABLES    TO anon, authenticated;
ALTER DEFAULT PRIVILEGES FOR ROLE postgres IN SCHEMA public GRANT ALL ON SEQUENCES TO anon, authenticated;
ALTER DEFAULT PRIVILEGES FOR ROLE postgres IN SCHEMA public GRANT EXECUTE ON FUNCTIONS TO PUBLIC, anon, authenticated;

-- ---- Reversa 1c -----------------------------------------------------
ALTER FUNCTION public.auto_create_site_property() SECURITY INVOKER RESET search_path;
GRANT EXECUTE ON FUNCTION public.promote_prospect_to_client(uuid)       TO PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.get_property_maintenance_status(uuid)  TO PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.auto_create_site_property()            TO PUBLIC, anon, authenticated;

-- ---- Reversa 1b -----------------------------------------------------
GRANT ALL ON ALL TABLES    IN SCHEMA public TO anon, authenticated;
GRANT ALL ON ALL SEQUENCES IN SCHEMA public TO anon, authenticated;

-- ---- Reversa 1a -----------------------------------------------------
-- (climate_ghi_history ya tenía RLS antes: se deja activada)
DO $$
DECLARE t text;
BEGIN
  FOREACH t IN ARRAY ARRAY[
    'app_settings','batteries','charge_controllers','clients','distributors',
    'fin_accounts','fin_categories','fin_fx_rates','fin_import_batches',
    'fin_import_items','fin_import_jobs','fin_invoice_lines',
    'fin_invoice_payments','fin_invoices','fin_recurring','fin_transactions',
    'fin_vendors','fixed_equipment_dimensions','inverters',
    'maintenance_visit_groups','maintenance_visits','monitoring_devices',
    'panels','price_imports','project_expenses','project_extras',
    'project_invoice_items','project_labor','project_payments','projects',
    'proposal_versions','proposals','prospects','service_defaults',
    'site_credentials','site_properties','tariff_tiers','tariff_types']
  LOOP
    EXECUTE format('ALTER TABLE public.%I DISABLE ROW LEVEL SECURITY', t);
  END LOOP;
END $$;
