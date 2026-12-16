-- 078 — ONVO: modelo real de cobro con tarjeta (2026-12-15).
-- Verificado contra 3 liquidaciones reales: comisión = % del monto + un fijo por pago (sin IVA
-- aparte), $3 por liquidación en tiempo real, y una "Retención de IVA" (0.777% hoy) que NO es
-- costo: Hacienda la acredita en la declaración de IVA. El modelo anterior (2.4% + 13% de IVA
-- sobre la comisión) no coincidía con los estados de cuenta. `onvo_iva_pct` queda en desuso (0).
-- Ningún pago tenía datos de ONVO al aplicar esta migración.

ALTER TABLE public.project_payments
  ADD COLUMN IF NOT EXISTS onvo_fixed_usd    numeric NOT NULL DEFAULT 0,  -- fijo por pago (~$0.25)
  ADD COLUMN IF NOT EXISTS onvo_payout_usd   numeric NOT NULL DEFAULT 0,  -- liquidación en tiempo real ($3)
  ADD COLUMN IF NOT EXISTS iva_retention_pct numeric NOT NULL DEFAULT 0;  -- retención de IVA (0.00777)

-- Reversa:
-- ALTER TABLE public.project_payments DROP COLUMN onvo_fixed_usd, DROP COLUMN onvo_payout_usd,
--   DROP COLUMN iva_retention_pct;
