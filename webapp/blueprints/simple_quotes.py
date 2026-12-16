"""Cotización sencilla (2026-12-15) — trabajos de servicio (mantenimiento,
reparación, eléctrico, otro) con líneas libres y cargo opcional de tarjeta.

Usa las mismas tablas que el wizard (`proposals` + `proposal_versions`), así que
la cotización sale en la lista de Cotizaciones con su número, sus versiones,
su estado y "Mover a Proyecto". El cálculo y el PDF viven en
`proposals/simple_quote.py`.

Rutas (prefijo /cotizaciones/sencilla):
    GET  /nueva                 formulario inicial (acepta ?project_id=)
    POST /nueva                 crea la cotización y abre el editor
    GET  /<pid>                 editor de la versión actual
    POST /<pid>/v/<vid>/guardar autoguardado (devuelve totales; ?full=1 todo el editor)
    POST /<pid>/v/<vid>/fila    agrega una línea libre
    POST /<pid>/v/<vid>/servicio agrega un servicio de Administración → Servicios
    POST /<pid>/v/<vid>/quitar/<i> quita una línea
    GET  /<pid>/v/<vid>/pdf     descarga el PDF (sin bloquear)
    POST /<pid>/v/<vid>/finalizar bloquea la versión y guarda su PDF
"""
from __future__ import annotations

from io import BytesIO

from flask import Blueprint, abort, redirect, render_template, request, send_file, url_for

from proposals import simple_quote as sq

bp = Blueprint("simple_quotes", __name__, url_prefix="/cotizaciones/sencilla")

TYPE_OPTIONS = [(k, v[0]) for k, v in sq.TYPE_LABELS.items()]


def _services() -> list[dict]:
    try:
        from database.supabase_client import get_client

        rows = (get_client().table("service_defaults").select("*").eq("enabled", True)
                .order("sort_order").execute().data or [])
    except Exception:
        rows = []
    return rows


def _match_client_id(name: str) -> str | None:
    if not name:
        return None
    try:
        from database.supabase_client import get_client

        rows = get_client().table("clients").select("id").ilike("name", name.strip()).limit(2).execute().data or []
        return rows[0]["id"] if len(rows) == 1 else None
    except Exception:
        return None


def _client_names() -> list[str]:
    try:
        from database.clients_db import list_all_clients

        return sorted({c.get("name") for c in list_all_clients() if c.get("name")})
    except Exception:
        return []


def _project(project_id: str | None) -> dict | None:
    if not project_id:
        return None
    try:
        from database.supabase_client import get_client

        rows = get_client().table("projects").select("id, title, client_name, system_type").eq("id", project_id).limit(1).execute().data
        return rows[0] if rows else None
    except Exception:
        return None


def _load(pid: str, vid: str | None = None):
    from database.proposals_db import get_proposal, get_version, list_versions

    try:
        proposal = get_proposal(pid)
    except Exception:
        proposal = None
    if not proposal:
        abort(404)
    if vid is None:
        versions = list_versions(pid)
        cur = next((v for v in versions if v["version_number"] == proposal.get("current_version_number")),
                   versions[-1] if versions else None)
        if not cur:
            abort(404)
        vid = cur["id"]
    version = get_version(vid)
    if not version or version.get("proposal_id") != pid:
        abort(404)
    blob = version.get("data") or {}
    if not sq.is_simple(blob):
        # Una cotización del wizard: su editor es el wizard.
        return redirect(url_for("proposals.index", abrir=pid))
    return proposal, version, blob


def _ctx(proposal: dict, version: dict, blob: dict, message: str | None = None) -> dict:
    from database.proposals_db import format_quote_number

    blob = sq.compute(blob)
    lang = (blob.get("meta") or {}).get("language", "es")
    project = _project(blob.get("project_id"))
    return {
        "pid": proposal["id"],
        "vid": version["id"],
        "proposal": proposal,
        "locked": bool(version.get("locked")),
        "quote_str": format_quote_number(proposal.get("quote_number"), proposal.get("created_at", ""), version["version_number"]),
        "blob": blob,
        "lang": lang,
        "costs": blob["costs"],
        "lines": [li for li in blob["costs"]["line_items"] if not li.get("card_fee")],
        "card_line": next((li for li in blob["costs"]["line_items"] if li.get("card_fee")), None),
        "card": blob.get("card") or {},
        "services": _services(),
        "type_options": TYPE_OPTIONS,
        "client_names": _client_names(),
        "project": project,
        "project_url": url_for("projects.detalle", pid=project["id"]) if project else None,
        "onvo": {"pct": sq.ONVO_PCT * 100, "per_payment": sq.ONVO_FIXED_USD + sq.ONVO_PAYOUT_USD},
        "message": message,
    }


def _save(proposal: dict, version: dict, blob: dict, form) -> dict:
    """Aplica el formulario, guarda la versión y sincroniza la fila de la cotización."""
    from database.proposals_db import (
        update_proposal_client,
        update_proposal_project_label,
        update_proposal_system_type,
        upsert_version,
    )

    old_lang = (blob.get("meta") or {}).get("language", "es")
    old_card = bool((blob.get("card") or {}).get("enabled"))
    blob = sq.apply_form(blob, form)
    new_lang = blob["meta"]["language"]
    new_card = bool(blob["card"]["enabled"])
    # Textos por defecto siguen al idioma y al pago con tarjeta; los editados se respetan.
    if new_lang != old_lang:
        st = proposal.get("system_type") or "otro"
        if blob.get("intro") in ("", sq.default_intro(st, old_lang)):
            blob["intro"] = sq.default_intro(st, new_lang)
    if (new_lang, new_card) != (old_lang, old_card):
        if blob.get("notes") in ([], sq.default_notes(old_lang, old_card)):
            blob["notes"] = sq.default_notes(new_lang, new_card)
    upsert_version(version["id"], blob, total_usd=blob["costs"]["total_usd"])

    name = blob["client"]["name"]
    if name and name != proposal.get("client_name"):
        update_proposal_client(proposal["id"], name, client_id=_match_client_id(name))
    st = form.get("system_type")
    if st in sq.TYPE_LABELS and st != proposal.get("system_type"):
        update_proposal_system_type(proposal["id"], st)
    label = (form.get("project_label") or "").strip()
    if label != (proposal.get("project_label") or ""):
        update_proposal_project_label(proposal["id"], label)
    return blob


# ── Crear ────────────────────────────────────────────────────────────────────

@bp.route("/nueva")
def nueva():
    project = _project(request.args.get("project_id"))
    st = (project or {}).get("system_type")
    return render_template(
        "simple_quotes/nueva.html",
        project=project,
        client_name=(project or {}).get("client_name") or request.args.get("cliente", ""),
        project_label=(project or {}).get("title") or "",
        system_type=st if st in sq.TYPE_LABELS else "mantenimiento",
        type_options=TYPE_OPTIONS,
        services=_services(),
        client_names=_client_names(),
        error=None,
    )


@bp.route("/nueva", methods=["POST"])
def crear():
    from database.proposals_db import create_proposal, upsert_version

    f = request.form
    name = (f.get("client_name") or "").strip()
    st = f.get("system_type") if f.get("system_type") in sq.TYPE_LABELS else "mantenimiento"
    lang = "en" if f.get("language") == "en" else "es"
    if not name:
        return render_template(
            "simple_quotes/nueva.html", project=_project(f.get("project_id")), client_name=name,
            project_label=f.get("project_label", ""), system_type=st, type_options=TYPE_OPTIONS,
            services=_services(), client_names=_client_names(), error="Escribe el nombre del cliente."), 400
    chosen = set(f.getlist("service"))
    services = [s for s in _services() if s["id"] in chosen]
    version = create_proposal(name, st, client_id=_match_client_id(name),
                              project_label=(f.get("project_label") or "").strip() or None)
    blob = sq.new_blob(name, location=(f.get("location") or "").strip(), system_type=st, language=lang,
                       project_id=f.get("project_id") or None, services=services)
    upsert_version(version["id"], blob, total_usd=blob["costs"]["total_usd"])
    return redirect(url_for("simple_quotes.editar", pid=version["proposal_id"]), code=303)


# ── Editar ───────────────────────────────────────────────────────────────────

@bp.route("/<pid>")
def editar(pid):
    loaded = _load(pid)
    if not isinstance(loaded, tuple):
        return loaded
    return render_template("simple_quotes/editor.html", **_ctx(*loaded))


def _editable(pid, vid):
    loaded = _load(pid, vid)
    if not isinstance(loaded, tuple):
        abort(404)
    proposal, version, blob = loaded
    if version.get("locked"):
        abort(409)
    return proposal, version, blob


@bp.route("/<pid>/v/<vid>/guardar", methods=["POST"])
def guardar(pid, vid):
    proposal, version, blob = _editable(pid, vid)
    blob = _save(proposal, version, blob, request.form)
    if request.args.get("full"):
        proposal, version, blob = _editable(pid, vid)
        return render_template("simple_quotes/_form.html", **_ctx(proposal, version, blob))
    return render_template("simple_quotes/_totals.html", **_ctx(proposal, version, blob))


@bp.route("/<pid>/v/<vid>/fila", methods=["POST"])
def fila(pid, vid):
    proposal, version, blob = _editable(pid, vid)
    blob = _save(proposal, version, blob, request.form)
    lines = [li for li in blob["costs"]["line_items"] if not li.get("card_fee")]
    lines.append({"item": "", "item_en": "", "qty": None, "unit_cost": 0.0, "iva_pct": 0.13,
                  "specs": "", "specs_en": ""})
    blob = _store_lines(proposal, version, blob, lines)
    return render_template("simple_quotes/_form.html", **_ctx(proposal, version, blob))


@bp.route("/<pid>/v/<vid>/servicio", methods=["POST"])
def servicio(pid, vid):
    proposal, version, blob = _editable(pid, vid)
    blob = _save(proposal, version, blob, request.form)
    sid = request.form.get("service_id")
    svc = next((s for s in _services() if s["id"] == sid), None)
    lines = [li for li in blob["costs"]["line_items"] if not li.get("card_fee")]
    if svc:
        lines.append(sq.service_line(svc))
    blob = _store_lines(proposal, version, blob, lines)
    return render_template("simple_quotes/_form.html", **_ctx(proposal, version, blob))


@bp.route("/<pid>/v/<vid>/quitar/<int:i>", methods=["POST"])
def quitar(pid, vid, i):
    proposal, version, blob = _editable(pid, vid)
    blob = _save(proposal, version, blob, request.form)
    lines = [li for li in blob["costs"]["line_items"] if not li.get("card_fee")]
    if 0 <= i < len(lines):
        lines.pop(i)
    blob = _store_lines(proposal, version, blob, lines)
    return render_template("simple_quotes/_form.html", **_ctx(proposal, version, blob))


def _store_lines(proposal, version, blob, lines) -> dict:
    from database.proposals_db import upsert_version

    blob = sq.compute({**blob, "costs": {**(blob.get("costs") or {}), "line_items": lines}})
    upsert_version(version["id"], blob, total_usd=blob["costs"]["total_usd"])
    return blob


# ── PDF ──────────────────────────────────────────────────────────────────────

def _pdf(proposal, version, blob) -> bytes:
    from database.proposals_db import format_quote_number

    vquote = format_quote_number(proposal.get("quote_number"), proposal.get("created_at", ""), version["version_number"])
    raw = version.get("locked_at") if version.get("locked") else ""
    vdate = None
    if raw:
        # locked_at viene en UTC: la fecha de la cotización es la de Costa Rica.
        from datetime import datetime, timezone
        from zoneinfo import ZoneInfo
        try:
            vdate = datetime.strptime(raw[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc).astimezone(
                ZoneInfo("America/Costa_Rica")).strftime("%d/%m/%Y")
        except ValueError:
            p = raw[:10].split("-")
            vdate = f"{p[2]}/{p[1]}/{p[0]}"
    return sq.generate_pdf(blob, proposal, vquote, version_date=vdate)


@bp.route("/<pid>/v/<vid>/pdf")
def pdf(pid, vid):
    loaded = _load(pid, vid)
    if not isinstance(loaded, tuple):
        abort(404)
    proposal, version, blob = loaded
    data = _pdf(proposal, version, blob)
    safe = "".join(ch if ch.isalnum() else "_" for ch in (proposal.get("client_name") or "cliente"))
    return send_file(BytesIO(data), mimetype="application/pdf", as_attachment=False,
                     download_name=f"cotizacion_{proposal.get('quote_number') or ''}_{safe}.pdf")


@bp.route("/<pid>/v/<vid>/finalizar", methods=["POST"])
def finalizar(pid, vid):
    from database.proposals_db import get_version, lock_version, save_pdf_path
    from proposals.generator import upload_pdf

    proposal, version, blob = _editable(pid, vid)
    blob = _save(proposal, version, blob, request.form)
    if not any(sq.has_content(li) for li in blob["costs"]["line_items"]):
        return render_template("simple_quotes/_form.html",
                               **_ctx(proposal, version, blob, message="Agrega al menos una línea antes de finalizar."))
    lock_version(vid)
    version = get_version(vid)
    data = _pdf(proposal, version, blob)
    try:
        path = upload_pdf(data, pid, version["version_number"], proposal.get("client_name") or "cliente")
        save_pdf_path(vid, path)
    except Exception:
        pass  # el PDF se puede volver a generar desde la lista de Cotizaciones
    dest = url_for("proposals.index", abrir=pid)
    if request.headers.get("HX-Request"):
        return "", 204, {"HX-Redirect": dest}
    return redirect(dest, code=303)
