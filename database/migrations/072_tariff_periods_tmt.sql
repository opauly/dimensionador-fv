-- 072: time-of-use tariffs (energy AND demand charged per period: punta / valle / noche) and CNFL's T-MT.
-- The existing tariff_tiers only know kWh blocks; a medium-voltage industrial tariff bills each period's energy per kWh and the
-- highest 15-minute demand of each period per kW. One row per (tariff, period).
-- Values: CNFL "Tarifas Vigentes" page, rigen desde 2026-01-01 (Alcance 161 La Gaceta 236, 2025-12-16), CVG included, MAXIMUM of the
-- band (CNFL may apply less case by case). Not included: IVA 13 %, bomberos, alumbrado público (as every other tariff here).
-- Hours (local): punta 10:01-12:30 and 17:31-20:00 (demand excludes Sat/Sun); valle 06:01-10:00 and 12:31-17:30; noche 20:01-06:00.
CREATE TABLE IF NOT EXISTS tariff_periods (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tariff_type_id  uuid NOT NULL REFERENCES tariff_types(id) ON DELETE CASCADE,
    period          text NOT NULL CHECK (period IN ('punta', 'valle', 'noche')),
    energy_rate_crc numeric NOT NULL,          -- ₡ per kWh
    demand_rate_crc numeric NOT NULL DEFAULT 0, -- ₡ per kW of the period's monthly maximum
    UNIQUE (tariff_type_id, period)
);
CREATE INDEX IF NOT EXISTS idx_tariff_periods_tariff_type_id ON tariff_periods(tariff_type_id);
ALTER TABLE tariff_periods ENABLE ROW LEVEL SECURITY;

INSERT INTO tariff_types (distributor_id, code, name, sector, access_charge_crc)
SELECT d.id, 'T-MT', 'Media tensión (T-MT)', 'industrial', 0
FROM distributors d
WHERE d.abbreviation = 'CNFL'
  AND NOT EXISTS (SELECT 1 FROM tariff_types x WHERE x.distributor_id = d.id AND x.code = 'T-MT');

INSERT INTO tariff_periods (tariff_type_id, period, energy_rate_crc, demand_rate_crc)
SELECT t.id, v.period, v.e, v.d
FROM tariff_types t
JOIN distributors d ON d.id = t.distributor_id AND d.abbreviation = 'CNFL'
CROSS JOIN (VALUES ('punta', 50.14, 8791.48), ('valle', 25.06, 6255.43), ('noche', 18.05, 3971.05)) AS v(period, e, d)
WHERE t.code = 'T-MT'
ON CONFLICT (tariff_type_id, period) DO NOTHING;
