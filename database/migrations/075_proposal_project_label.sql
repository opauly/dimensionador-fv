-- 075 — Proyecto / espacio de una cotización (2026-12-06).
-- Una propiedad con varios inmuebles (p. ej. Yarka: casa principal + 3 casas de guarda)
-- lleva una cotización por sistema, todas a nombre del mismo cliente. Este texto libre
-- las distingue en la lista, en la búsqueda y en el PDF ("Yarka – Casa de guarda 2").
-- Nullable: las cotizaciones existentes quedan sin proyecto y se ven igual que antes.
ALTER TABLE public.proposals ADD COLUMN IF NOT EXISTS project_label text;
