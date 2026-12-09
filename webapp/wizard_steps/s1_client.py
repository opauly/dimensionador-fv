"""Step 1 — Cliente. Port of wizard/common.py:step2_client() (Streamlit's
*display* step 1 — see webapp/wizard_steps/common.py's docstring on the
legacy name inversion this port drops).

Per PLAN_PHASE20_PROPOSALS_JINJA.md §1.3, this module exposes exactly one
`build_context(blob) -> dict`, used by the full-page GET and by the
search/select fragment routes alike — with one necessary wrinkle: `GET
/cotizaciones/asistente/nueva` has no proposal row yet, so there is no real
persisted blob to read. `build_context(None)` (and the ephemeral,
not-yet-saved `{"client": {...}}` shape passed by the search/select
fragments before a row exists) both mean "here is the client data to
display", not "here is the version's durable blob" — see the module-level
note below for exactly which callers persist and which don't.
"""
from __future__ import annotations


# What the client sent, kept with the draft so it can be consulted in any step (and by the AI helpers): an append-only list in
# `client["requests"]`, each entry {"ts": ISO datetime, "source": one of REQUEST_SOURCES, "text": what was pasted}.
REQUEST_SOURCES = ("WhatsApp", "Correo", "Llamada", "En persona", "Otro")


def merge_requests(existing_client: dict | None, form) -> list[dict]:
    """The draft's request log plus the entry typed in this form submit (when there is one). Never drops old entries."""
    from datetime import datetime

    log = [dict(e) for e in ((existing_client or {}).get("requests") or []) if isinstance(e, dict) and e.get("text")]
    text = (form.get("request_text") or "").strip()
    if text:
        source = form.get("request_source") or "Otro"
        log.append({"ts": datetime.now().isoformat(timespec="minutes"),
                    "source": source if source in REQUEST_SOURCES else "Otro", "text": text})
    return log


def parse_form(form) -> dict:
    """`request.form` -> the six client fields (+ client_id, if a search
    result was actively selected), matching wizard/common.py:step2_client()'s
    own field set and its NISE "N/A" default exactly."""
    return {
        "name": (form.get("name") or "").strip(),
        "empresa": (form.get("empresa") or "").strip(),
        "phone": (form.get("phone") or "").strip(),
        "email": (form.get("email") or "").strip(),
        "location": (form.get("location") or "").strip(),
        "nise": (form.get("nise") or "").strip() or "N/A",
        "client_id": (form.get("client_id") or "").strip() or None,
        # Proyecto / espacio (migration 075): kept in the blob AND mirrored onto proposals.project_label, which the list,
        # search and PDF read. Several quotes for one client (one per building of a property) are told apart by it.
        "project_label": (form.get("project_label") or "").strip(),
    }


def _norm_name(name: str | None) -> str:
    """Name key for matching: no accents, lower case, single spaces ("María  José" == "maria jose")."""
    import unicodedata

    s = unicodedata.normalize("NFKD", name or "").encode("ascii", "ignore").decode("ascii")
    return " ".join(s.lower().split())


def _find_by_name(rows: list[dict], name: str) -> dict | None:
    key = _norm_name(name)
    return next((r for r in rows if key and _norm_name(r.get("name")) == key), None)


def resolve_client(result: dict, existing: dict | None = None) -> dict:
    """Port of pages/02_new_proposal.py L141-166's prospect-vs-client rule, plus a guard against duplicates (2026-12-06):

    1. A client actively selected via search (`client_id`) only gets its BLANK fields filled in via upsert_client().
    2. A typed name equal to an existing client (ignoring accents, case and spaces) is linked to that client, as if
       it had been selected — before this a typed "Karen Montealegre" became a new prospect even though she was a client.
    3. Re-saving Step 1 of a draft that already has a prospect, same name, keeps that prospect (`existing` is the
       draft's saved client section). Before this every re-save created another prospect row.
    4. A typed name equal to an existing prospect reuses it.
    5. Anything else becomes a new prospect (promoted to client when a proposal for them is marked "won").
    All wrapped in the same silent try/except as the original."""
    try:
        if not result.get("client_id"):
            from database.clients_db import list_all_clients

            match = _find_by_name(list_all_clients(), result["name"])
            if match:
                result = {**result, "client_id": match["id"], "name": match["name"]}
        if result.get("client_id"):
            from database.clients_db import upsert_client

            result.pop("prospect_id", None)
            upsert_client(
                name=result["name"], empresa=result.get("empresa", ""),
                phone=result.get("phone", ""), email=result.get("email", ""),
            )
            return result

        prev = existing or {}
        if prev.get("prospect_id") and _norm_name(prev.get("name")) == _norm_name(result["name"]):
            return {**result, "prospect_id": prev["prospect_id"]}

        from database.prospects_db import create_prospect, list_all_prospects

        match = _find_by_name(list_all_prospects(), result["name"])
        if match:
            return {**result, "prospect_id": match["id"]}
        prospect = create_prospect(
            name=result["name"], empresa=result.get("empresa", ""),
            phone=result.get("phone", ""), email=result.get("email", ""),
        )
        result = {**result, "prospect_id": prospect["id"]}
    except Exception:
        pass
    return result


def search_matches(query: str) -> list[dict]:
    """Live client search fragment data — port of step2_client()'s
    `search_clients(search_query)` call (same 2-char minimum)."""
    from database.clients_db import search_clients

    if not query or len(query) < 2:
        return []
    matches = search_clients(query)
    return [
        {
            "id": m["id"],
            "name": m["name"],
            "sub": f"{m.get('phone') or ''} {m.get('email') or ''}".strip(),
        }
        for m in matches
    ]


def client_fields_by_id(client_id: str) -> dict:
    """Fields to fill in when a search result is clicked — port of
    step2_client()'s `_on_client_select()`. `location`/`nise` are NOT columns
    on the `clients` table (search_clients() never selects them either), so
    they land blank/"N/A" here exactly as they do in the Streamlit callback —
    a faithful port of that quirk, not a bug introduced here."""
    from database.clients_db import get_client_by_id

    c = get_client_by_id(client_id) or {}
    return {
        "client_id": c.get("id"),
        "name": c.get("name") or "",
        "empresa": c.get("empresa") or "",
        "phone": c.get("phone") or "",
        "email": c.get("email") or "",
        "location": "",
        "nise": "N/A",
    }


def prev_options(client_id: str | None, name: str | None) -> list[dict]:
    """Previous-proposals selector data — port of step2_client()'s
    `list_proposals_by_client()` block, including its label format and the
    [Enviada]/[Bloqueada] suffixes."""
    if not client_id and not name:
        return []
    from database.proposals_db import format_quote_number, list_proposals_by_client

    prev = list_proposals_by_client(client_id=client_id or "", client_name=name or "")
    options = []
    for p in prev:
        for v in sorted(p.get("proposal_versions") or [], key=lambda x: x["version_number"]):
            qn = format_quote_number(p.get("quote_number"), p.get("created_at", ""), v["version_number"])
            icons = (
                (" [Enviada]" if v.get("sent_to_client") else "")
                + (" [Bloqueada]" if v.get("locked") else "")
            )
            proj = f" — {p['project_label']}" if p.get("project_label") else ""
            label = f"{qn}{proj} — {p.get('system_type') or ''} — ${v.get('total_usd') or 0:,.0f}{icons}"
            options.append({"label": label, "version_id": v["id"]})
    return options


def build_context(blob: dict | None) -> dict:
    """The step's one build_context(): everything s1_client.html /
    _s1_fields.html need. `blob` is either a real persisted version blob
    (GET on an existing /<vid>/paso/1) or an ephemeral `{"client": {...}}`
    shape standing in for one when there is no row yet (GET /nueva, or a
    search/select fragment for either case) — see module docstring."""
    client = (blob or {}).get("client") or {}
    name = client.get("name") or ""
    client_id = client.get("client_id")
    return {
        "client": {
            "client_id": client_id,
            "name": name,
            "empresa": client.get("empresa") or "",
            "phone": client.get("phone") or "",
            "email": client.get("email") or "",
            "location": client.get("location") or "",
            "nise": client.get("nise") or "N/A",
            "project_label": client.get("project_label") or "",
        },
        "prev_options": prev_options(client_id, name),
        "client_requests": list(reversed([e for e in (client.get("requests") or []) if isinstance(e, dict) and e.get("text")])),
        "request_sources": REQUEST_SOURCES,
    }
