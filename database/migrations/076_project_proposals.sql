-- 076 — Un proyecto con varias cotizaciones (2026-12-14).
-- Una propiedad con varios sistemas (p. ej. Yarka: casa principal + 3 casas de guarda) se cotiza
-- con una cotización por sistema, pero se ejecuta y se cobra como UN proyecto. Más adelante se le
-- suman otras cotizaciones (mano de obra, diseño, materiales). Esta tabla dice qué cotizaciones
-- forman cada proyecto y cuánto aportó cada una al contrato.
-- projects.proposal_id se mantiene: es la primera cotización (la que creó el proyecto).
CREATE TABLE IF NOT EXISTS public.project_proposals (
  id               uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  project_id       uuid NOT NULL REFERENCES public.projects(id) ON DELETE CASCADE,
  proposal_id      uuid NOT NULL UNIQUE REFERENCES public.proposals(id) ON DELETE CASCADE,
  version_id       uuid REFERENCES public.proposal_versions(id) ON DELETE SET NULL,
  contract_usd     numeric NOT NULL DEFAULT 0,   -- total con IVA que esta cotización sumó al contrato
  contract_iva_usd numeric NOT NULL DEFAULT 0,
  quoted_usd       numeric NOT NULL DEFAULT 0,
  created_at       timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS project_proposals_project_idx ON public.project_proposals(project_id);
ALTER TABLE public.project_proposals ENABLE ROW LEVEL SECURITY;

-- Proyectos ya promovidos: su única cotización queda registrada.
INSERT INTO public.project_proposals (project_id, proposal_id, version_id, contract_usd, contract_iva_usd, quoted_usd, created_at)
SELECT id, proposal_id, version_id, coalesce(contract_usd, 0), coalesce(contract_iva_usd, 0),
       coalesce(quoted_usd, contract_usd, 0), created_at
FROM public.projects
WHERE proposal_id IS NOT NULL
ON CONFLICT (proposal_id) DO NOTHING;
