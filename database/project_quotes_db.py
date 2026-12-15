"""Un proyecto con varias cotizaciones (migración 076, 2026-12-14).

A property with several systems (Yarka: casa principal + 3 casas de guarda) is
quoted one system per quote but run and billed as ONE project, and later quotes
(labor, design, materials) are added to that same project. `project_proposals`
records which quotes make up each project and what each added to the contract.

`projects.proposal_id` stays the first quote (the one that created the project),
so every screen that reads it keeps working. The contract, its IVA and the quoted
total on `projects` are the SUM over the linked quotes; a negotiated discount
stays a project-level figure (contract_usd vs quoted_usd), as before.
"""
from __future__ import annotations

from database.supabase_client import get_client
from database.projects_db import (
    _clean,
    derive_budget_rows,
    derive_contract_terms,
    list_payments,
    promote_to_project,
    update_project,
)


def won_version_id(proposal: dict) -> str | None:
    """The version the client accepted: the proposal's current version."""
    rows = (get_client().table("proposal_versions").select("id, version_number")
            .eq("proposal_id", proposal["id"]).execute().data or [])
    cur = proposal.get("current_version_number")
    hit = next((r for r in rows if r["version_number"] == cur), None)
    if hit is None and rows:
        hit = max(rows, key=lambda r: r["version_number"])
    return hit["id"] if hit else None


def project_for_proposal(proposal_id: str) -> dict | None:
    """The project a quote belongs to (as its first quote or added later)."""
    db = get_client()
    link = db.table("project_proposals").select("project_id").eq("proposal_id", proposal_id).limit(1).execute().data
    if link:
        rows = db.table("projects").select("*").eq("id", link[0]["project_id"]).limit(1).execute().data
        return rows[0] if rows else None
    rows = db.table("projects").select("*").eq("proposal_id", proposal_id).limit(1).execute().data
    return rows[0] if rows else None


def list_project_quotes(project_id: str) -> list[dict]:
    rows = (get_client().table("project_proposals")
            .select("proposal_id, version_id, contract_usd, quoted_usd, created_at, "
                    "proposals(quote_number, project_label, system_type, client_name)")
            .eq("project_id", project_id).order("created_at").execute().data or [])
    return rows


def _linked_ids() -> set[str]:
    rows = get_client().table("project_proposals").select("proposal_id").execute().data or []
    return {r["proposal_id"] for r in rows}


def linkable_quotes(proposal: dict) -> list[dict]:
    """Other WON quotes of the same client that are in no project yet."""
    db = get_client()
    q = db.table("proposals").select("id, quote_number, project_label, system_type, current_version_number, client_id, client_name").eq("status", "won")
    q = q.eq("client_id", proposal["client_id"]) if proposal.get("client_id") else q.eq("client_name", proposal.get("client_name") or "")
    rows = q.execute().data or []
    taken = _linked_ids()
    return sorted((r for r in rows if r["id"] != proposal["id"] and r["id"] not in taken),
                  key=lambda r: (r.get("quote_number") or 0))


def client_projects(proposal: dict) -> list[dict]:
    """Open projects of the same client — where a quote can be added."""
    rows = (get_client().table("projects").select("id, title, client_name, status, contract_usd, created_at")
            .eq("client_name", proposal.get("client_name") or "").execute().data or [])
    return [r for r in rows if r.get("status") not in ("completed", "cancelled")]


def short_label(label: str | None) -> str:
    """"Yarka – Casa de guarda 2" -> "Casa de guarda 2" (the part after the dash)."""
    label = (label or "").strip()
    for sep in (" – ", " — ", " - "):
        if sep in label:
            return label.split(sep, 1)[1].strip()
    return label


def group_title(labels: list[str | None]) -> str:
    """"Yarka – Casa principal", "Yarka – Casa de guarda 2" -> "Yarka"."""
    heads = set()
    for lbl in labels:
        lbl = (lbl or "").strip()
        for sep in (" – ", " — ", " - "):
            if sep in lbl:
                lbl = lbl.split(sep, 1)[0].strip()
                break
        heads.add(lbl)
    return heads.pop() if len(heads) == 1 else ""


def combined_terms(items: list[tuple[dict, dict]], prefix: bool) -> dict:
    """`items` = [(proposal, version)]. Contract, IVA and quoted totals summed;
    budget rows from every quote, skipping $0 lines, each prefixed with the
    quote's space ("Casa principal – Baterías") when `prefix`."""
    contract = iva = 0.0
    budget: list[dict] = []
    per_quote = []
    for proposal, version in items:
        t = derive_contract_terms(version)
        contract += t["contract_usd"]
        iva += t["contract_iva_usd"]
        per_quote.append({"proposal_id": proposal["id"], "version_id": version["id"],
                          "contract_usd": round(t["contract_usd"], 2), "contract_iva_usd": round(t["contract_iva_usd"], 2)})
        tag = short_label(proposal.get("project_label")) or (f"Cotización {proposal['quote_number']}" if proposal.get("quote_number") else "")
        # The budget is COST (what Pauly will pay), not the sale price: each line's
        # qty × unit_cost, before the margin — so the project's profit shows up.
        lines = ((version.get("data") or {}).get("costs") or {}).get("line_items") or []
        for r, li in zip(derive_budget_rows(version), lines):
            qty = 1.0 if li.get("qty") is None else float(li["qty"])
            cost = round(qty * float(li.get("unit_cost") or 0), 2) if li.get("unit_cost") is not None else r["budgeted_usd"]
            if not cost:
                continue
            desc = f"{tag} – {r['description']}" if prefix and tag else r["description"]
            # "Accesorios" (Lynx, fusibles, cables de comunicación) are materials; the generic
            # keyword map knows no "accesorio" and would drop them into Extras.
            category = "materiales" if "accesorio" in (r["description"] or "").lower() else r["category"]
            budget.append({**r, "description": desc, "budgeted_usd": cost, "category": category})
    return {"contract_usd": round(contract, 2), "contract_iva_usd": round(iva, 2),
            "quoted_usd": round(contract, 2), "budget_rows": budget, "per_quote": per_quote}


def _insert_links(project_id: str, per_quote: list[dict]) -> None:
    taken = _linked_ids()
    rows = [{"project_id": project_id, **q, "quoted_usd": q["contract_usd"]}
            for q in per_quote if q["proposal_id"] not in taken]
    if rows:
        get_client().table("project_proposals").insert(rows).execute()


def promote_group(per_quote: list[dict], contract_usd: float, contract_iva_usd: float,
                  budget_rows: list[dict], payment_schedule: list[dict],
                  price_adjustment_reason: str | None = None, title: str | None = None) -> dict:
    """Create ONE project from one or more won quotes. The first quote becomes
    `projects.proposal_id`; all of them are linked."""
    taken = _linked_ids()
    dup = [q for q in per_quote if q["proposal_id"] in taken]
    if dup:
        raise ValueError("Una de las cotizaciones ya está en un proyecto.")
    first = per_quote[0]
    project = promote_to_project(
        first["proposal_id"], first["version_id"], contract_usd,
        contract_iva_usd=contract_iva_usd, budget_rows=budget_rows,
        payment_schedule=payment_schedule, price_adjustment_reason=price_adjustment_reason,
    )
    quoted = round(sum(q["contract_usd"] for q in per_quote), 2)
    fields = {"quoted_usd": quoted}
    if title:
        fields["title"] = title.strip()
    project = update_project(project["id"], **fields)
    _insert_links(project["id"], per_quote)
    return project


def add_to_project(project_id: str, per_quote: list[dict], contract_usd: float, contract_iva_usd: float,
                   budget_rows: list[dict], payment_schedule: list[dict]) -> dict:
    """Add won quotes to an existing project: the contract, its IVA and the
    quoted total grow by what they add; their budget rows and payments are
    appended (payments numbered after the existing ones)."""
    taken = _linked_ids()
    if any(q["proposal_id"] in taken for q in per_quote):
        raise ValueError("Una de las cotizaciones ya está en un proyecto.")
    db = get_client()
    project = db.table("projects").select("*").eq("id", project_id).single().execute().data
    if not project:
        raise ValueError("Proyecto no encontrado.")
    quoted_add = round(sum(q["contract_usd"] for q in per_quote), 2)
    project = update_project(
        project_id,
        contract_usd=round(float(project.get("contract_usd") or 0) + float(contract_usd), 2),
        contract_iva_usd=round(float(project.get("contract_iva_usd") or 0) + float(contract_iva_usd), 2),
        quoted_usd=round(float(project.get("quoted_usd") or project.get("contract_usd") or 0) + quoted_add, 2),
    )
    if budget_rows:
        db.table("project_expenses").insert([
            _clean("project_expenses", {"project_id": project_id, "category": r["category"],
                                        "description": r["description"], "amount_usd": 0, "iva_rate": 0,
                                        "paid": False, "budgeted_usd": r.get("budgeted_usd")})
            for r in budget_rows]).execute()
    if payment_schedule:
        start = max([int(p.get("payment_number") or 0) for p in list_payments(project_id)] + [0])
        db.table("project_payments").insert([
            _clean("project_payments", {"project_id": project_id, "payment_number": start + i,
                                        "amount_usd": r["amount_usd"], "paid": False})
            for i, r in enumerate(payment_schedule, start=1)]).execute()
    _insert_links(project_id, per_quote)
    return project
