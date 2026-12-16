-- 077 — Cotizaciones sencillas (2026-12-15).
-- Trabajos de servicio (mantenimiento, reparación, eléctrico, otro) se cotizan con la
-- misma numeración, versiones y PDF que el wizard, pero solo con líneas libres
-- (mano de obra, materiales, …) y un cargo opcional por pago con tarjeta.
-- La tabla proposals solo aceptaba los tres tipos de sistema solar: se amplía.

ALTER TABLE public.proposals DROP CONSTRAINT IF EXISTS proposals_system_type_check;
ALTER TABLE public.proposals ADD CONSTRAINT proposals_system_type_check
  CHECK (system_type = ANY (ARRAY['grid_zero', 'off_grid', 'hybrid',
                                  'mantenimiento', 'reparacion', 'electrico', 'otro']));

-- Reversa (solo si no quedan cotizaciones de servicio):
-- ALTER TABLE public.proposals DROP CONSTRAINT proposals_system_type_check;
-- ALTER TABLE public.proposals ADD CONSTRAINT proposals_system_type_check
--   CHECK (system_type = ANY (ARRAY['grid_zero', 'off_grid', 'hybrid']));
