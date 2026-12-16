from __future__ import annotations
"""«Ver» on a quote version — one small menu (PDF, Lista de materiales, Unifilar, Plano de taller, Wizard) and read-only previews.

The engineering documents (Lista, Unifilar, Plano) normally exist only inside a Proyecto. Here they are built from the quote
version itself through a *virtual project* (nothing is saved, no project is created) using the very same code the Proyectos tabs use
(`projects_design.load`, `materials.engine`, `unifilar.config_builder`, `plano.service`), so what you see before «Ganada» is what the
project will show afterwards. Answers the design cannot give (grid injection, wall size) come from the page's query string and are
never stored.
"""
from io import BytesIO

from flask import Blueprint, Response, abort, render_template, request, url_for

bp = Blueprint("documentos", __name__, url_prefix="/documentos")


def techo_has_photo(project: dict, d: dict) -> bool:
    from webapp.blueprints.techo import has_photo

    return has_photo(project, d)


def _load(vid: str):
    """(version, proposal, virtual_project, design) — 404 for an unknown version."""
    from database.proposals_db import get_proposal, get_version
    from webapp.blueprints import projects_design
    from wizard import draft

    try:
        version = get_version(vid)
    except Exception:                                   # noqa: BLE001
        version = None
    if not version:
        abort(404)
    proposal = get_proposal(version["proposal_id"]) or {}
    blob = draft.load(vid)
    project = {
        "id": None, "proposal_id": version["proposal_id"], "client_name": proposal.get("client_name") or (blob.get("client") or {}).get("name"),
        "system_type": (blob.get("meta") or {}).get("system_type") or proposal.get("system_type"), "tech_spec": {"version_id": vid},
    }
    return version, proposal, project, projects_design.load(project)


def _vquote(version: dict, proposal: dict) -> str:
    from database.proposals_db import format_quote_number

    return format_quote_number(proposal.get("quote_number"), proposal.get("created_at", ""), version.get("version_number", 1))


def _safe(name: str | None) -> str:
    return "".join(ch for ch in (name or "Cotizacion").replace(" ", "_") if ch.isalnum() or ch == "_") or "Cotizacion"


def _unifilar_answers(args) -> dict:
    from unifilar import config_builder as CB

    return CB.clean_answers({"export": args.get("export") or None, "revision": args.get("revision") or "A", "draft": True})


def _plano_answers(args) -> dict:
    from plano import service

    return service.clean_answers({"wall_w_m": args.get("wall_w_m"), "wall_h_m": args.get("wall_h_m"), "margin_mm": args.get("margin_mm")})


def _lista(project: dict, d: dict):
    from materials import engine

    return engine.build_list(d["eq"], d["wiring"], d["spec"], engine.layout_from_blob(d["blob"]), project.get("system_type"))


# ── menu (modal) ─────────────────────────────────────────────────────────


@bp.route("/<vid>/menu")
def menu(vid):
    from webapp.blueprints.proposals import _signed_url

    version, proposal, project, d = _load(vid)
    pdf_url = _signed_url(version["pdf_path"]) if version.get("pdf_path") else None
    items = [
        {"icon": "📄", "title": "Propuesta (PDF)", "sub": "Lo que ve el cliente" if pdf_url else "Esta versión aún no tiene PDF generado",
         "href": pdf_url, "new_tab": True},
        {"icon": "🧾", "title": "Lista de materiales (BOM)", "sub": d["empty"] or "Lo que se compra; descarga en PDF o Excel",
         "href": None if d["empty"] else url_for("documentos.lista", vid=vid)},
        {"icon": "⚡", "title": "Diagrama unifilar", "sub": d["empty"] or "Dibujo de una hoja con calibres y breakers",
         "href": None if d["empty"] else url_for("documentos.unifilar", vid=vid)},
        {"icon": "📐", "title": "Plano de taller", "sub": d["empty"] or "Acomodo de equipos en una pared y pared mínima",
         "href": None if d["empty"] else url_for("documentos.plano", vid=vid)},
        {"icon": "🏠", "title": "Plano de techo", "sub": d["empty"] or "Foto aérea con los paneles a escala: ver si caben",
         "href": None if d["empty"] else url_for("techo.page", kind="c", oid=vid)},
        {"icon": "📦", "title": "Láminas juntas (un solo PDF)",
         "sub": d["empty"] or ("Unifilar, plano de techo y plano de taller, en ese orden" if techo_has_photo(project, d) else "Falta la foto aérea del plano de techo"),
         "href": url_for("documentos.laminas_version", vid=vid) if (not d["empty"] and techo_has_photo(project, d)) else None},
        {"icon": "👁", "title": "Cotización completa (wizard)", "sub": "Los 9 pasos, solo lectura",
         "href": url_for("wizard.abrir", vid=vid) if version.get("locked") else None},
    ]
    return render_template("documentos/_menu.html", title=_vquote(version, proposal), client=project.get("client_name") or "", items=items,
                           note="Vista previa: no crea proyecto ni guarda nada.")


def _is_service_project(project: dict) -> bool:
    """Mantenimiento / reparación / eléctrico / otro, o un proyecto sin cotización del wizard: no hay
    diseño (BOM, unifilar, planos), solo las cotizaciones sencillas vinculadas."""
    from proposals.simple_quote import TYPE_LABELS

    return not project.get("proposal_id") or project.get("system_type") in TYPE_LABELS


def _service_menu(project: dict):
    """«Ver» de un proyecto de servicio: el PDF de cada cotización vinculada (migración 076)."""
    from database.project_quotes_db import list_project_quotes, short_label
    from database.proposals_db import format_quote_number
    from database.supabase_client import get_client
    from webapp.blueprints.proposals import _signed_url

    items = []
    for r in list_project_quotes(project["id"]):
        pr = r.get("proposals") or {}
        v = (get_client().table("proposal_versions").select("version_number, pdf_path, locked")
             .eq("id", r.get("version_id")).limit(1).execute().data or [{}])[0] if r.get("version_id") else {}
        number = format_quote_number(pr.get("quote_number"), r.get("created_at") or "", v.get("version_number") or 1)
        if v.get("pdf_path"):
            href = _signed_url(v["pdf_path"])
        elif r.get("version_id"):
            href = url_for("simple_quotes.pdf", pid=r["proposal_id"], vid=r["version_id"])
        else:
            href = None
        items.append({"icon": "📄", "title": f"Cotización {number} (PDF)",
                      "sub": f"{short_label(pr.get('project_label')) or 'Cotización'} · ${float(r.get('contract_usd') or 0):,.2f}",
                      "href": href, "new_tab": True})
        items.append({"icon": "✏️", "title": "Abrir en Cotizaciones", "sub": "Versiones, nueva versión y estado",
                      "href": url_for("proposals.index", abrir=r["proposal_id"])})
    note = None if items else "Este proyecto no tiene cotización vinculada."
    return render_template("documentos/_menu.html", title=project.get("client_name") or "Proyecto",
                           client="Documentos del proyecto", items=items, note=note)


@bp.route("/proyecto/<pid>/menu")
def menu_proyecto(pid):
    """Same menu inside Proyectos (its «Ver» button): the project's own, editable pages for the engineering documents."""
    from database.projects_db import get_project
    from webapp.blueprints import projects_design
    from webapp.blueprints.proposals import _signed_url

    project = get_project(pid)
    if not project:
        abort(404)
    if _is_service_project(project):
        return _service_menu(project)
    d = projects_design.load(project)
    chosen = d.get("chosen") or {}
    pdf_url = _signed_url(chosen["pdf_path"]) if chosen.get("pdf_path") else None
    empty = d["empty"]
    items = [
        {"icon": "📄", "title": "Propuesta (PDF)", "sub": "Lo que ve el cliente" if pdf_url else "La cotización no tiene PDF generado",
         "href": pdf_url, "new_tab": True},
        {"icon": "🧾", "title": "Lista de materiales (BOM)", "sub": empty or "Editable: cantidades, comentarios y extras; descarga en PDF o Excel", "href": None if empty else url_for("projects.documento", pid=pid, tab="lista")},
        {"icon": "⚡", "title": "Diagrama unifilar", "sub": empty or "Editable: responde las preguntas del diseño y descarga el dibujo", "href": None if empty else url_for("projects.documento", pid=pid, tab="unifilar")},
        {"icon": "📐", "title": "Plano de taller", "sub": empty or "Editable: pared, márgenes y acomodo de equipos", "href": None if empty else url_for("projects.documento", pid=pid, tab="plano")},
        {"icon": "🏠", "title": "Plano de techo", "sub": empty or "Foto aérea con los paneles a escala: ver si caben", "href": None if empty else url_for("techo.page", kind="p", oid=pid)},
        {"icon": "📦", "title": "Láminas juntas (un solo PDF)",
         "sub": empty or ("Unifilar, plano de techo y plano de taller, en ese orden" if techo_has_photo(project, d) else "Falta la foto aérea del plano de techo"),
         "href": url_for("documentos.laminas_proyecto", pid=pid) if (not empty and techo_has_photo(project, d)) else None},
        {"icon": "👁", "title": "Cotización completa (wizard)", "sub": "Los 9 pasos, solo lectura",
         "href": url_for("wizard.abrir", vid=chosen["id"]) if chosen.get("locked") else None},
    ]
    return render_template("documentos/_menu.html", title=project.get("client_name") or "Proyecto", client="Documentos del proyecto", items=items, note=None)


@bp.route("/<vid>/laminas.pdf")
def laminas_version(vid):
    from webapp import laminas

    try:
        data, name = laminas.for_version(vid, request.args)
    except ValueError as exc:
        return Response(str(exc), status=409)
    return Response(data, mimetype="application/pdf", headers={"Content-Disposition": f'attachment; filename="{_safe(name)}_Laminas.pdf"'})


@bp.route("/proyecto/<pid>/laminas.pdf")
def laminas_proyecto(pid):
    from webapp import laminas

    try:
        data, name = laminas.for_project(pid)
    except ValueError as exc:
        return Response(str(exc), status=409)
    return Response(data, mimetype="application/pdf", headers={"Content-Disposition": f'attachment; filename="{_safe(name)}_Laminas.pdf"'})


# ── pages ────────────────────────────────────────────────────────────────


@bp.route("/<vid>/lista")
def lista(vid):
    version, proposal, project, d = _load(vid)
    sections: list[dict] = []
    if not d["empty"]:
        result = _lista(project, d)
        for ln in (x for x in result["lines"] if x["qty"]):
            if not sections or sections[-1]["name"] != ln["section"]:
                sections.append({"name": ln["section"], "groups": []})
            groups = sections[-1]["groups"]
            if not groups or groups[-1]["name"] != (ln["group"] or ""):
                groups.append({"name": ln["group"] or "", "lines": []})
            groups[-1]["lines"].append(ln)
    return render_template("documentos/page.html", vid=vid, active="lista", title=_vquote(version, proposal),
                           client=project.get("client_name") or "", empty=d["empty"], sections=sections)


@bp.route("/<vid>/lista.pdf")
def lista_pdf(vid):
    version, proposal, project, d = _load(vid)
    if d["empty"]:
        return Response(d["empty"], status=409)
    try:
        from materials.export_pdf import build_pdf
    except ModuleNotFoundError:
        return Response("Falta instalar reportlab: pip install -r requirements.txt", status=500)
    name = project.get("client_name") or "Cotización"
    data = build_pdf(_lista(project, d)["lines"], "Solicitud de materiales", f"Cotización {_vquote(version, proposal)} - {name}")
    return Response(data, mimetype="application/pdf", headers={"Content-Disposition": f'inline; filename="{_safe(name)}_Lista_de_materiales.pdf"'})


@bp.route("/<vid>/lista.xlsx")
def lista_xlsx(vid):
    from materials.export_xlsx import build_workbook

    version, proposal, project, d = _load(vid)
    if d["empty"]:
        return Response(d["empty"], status=409)
    name = project.get("client_name") or "Cotización"
    data = build_workbook(_lista(project, d)["lines"], f"Solicitud de materiales — {name}")
    return Response(data, mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": f'attachment; filename="{_safe(name)}_Solicitud_de_materiales.xlsx"'})


@bp.route("/<vid>/unifilar")
def unifilar(vid):
    from unifilar import config_builder as CB

    version, proposal, project, d = _load(vid)
    ctx = {}
    if not d["empty"]:
        answers = _unifilar_answers(request.args)
        cfg, problems = CB.build_config(project, d, answers, None)
        kind = CB.drawing_kind(project, d["wiring"])
        ctx = dict(answers=answers, problems=problems, kind=kind, kind_text=CB.KIND_TEXT.get(kind, ""), export_choices=CB.EXPORT_CHOICES,
                   ready=cfg is not None, qs=request.query_string.decode())
    return render_template("documentos/page.html", vid=vid, active="unifilar", title=_vquote(version, proposal),
                           client=project.get("client_name") or "", empty=d["empty"], **ctx)


@bp.route("/<vid>/unifilar.pdf")
def unifilar_pdf(vid):
    from unifilar import config_builder as CB
    from unifilar.generate_unifilar import build

    version, proposal, project, d = _load(vid)
    if d["empty"]:
        return Response(d["empty"], status=409)
    cfg, problems = CB.build_config(project, d, _unifilar_answers(request.args), None)
    if cfg is None:
        return Response("No se puede generar el unifilar: " + " ".join(problems["blockers"]), status=409)
    out = BytesIO()
    build(cfg, out)
    return Response(out.getvalue(), mimetype="application/pdf",
                    headers={"Content-Disposition": f'inline; filename="{_safe(project.get("client_name"))}_Unifilar_borrador.pdf"'})


@bp.route("/<vid>/plano")
def plano(vid):
    from plano import service

    version, proposal, project, d = _load(vid)
    ctx = {}
    if not d["empty"]:
        lines = [ln for ln in _lista(project, d)["lines"] if ln["qty"]]
        answers = _plano_answers(request.args)
        ctx = dict(answers=answers, comp=service.compute(project, d, lines, answers), qs=request.query_string.decode())
    return render_template("documentos/page.html", vid=vid, active="plano", title=_vquote(version, proposal),
                           client=project.get("client_name") or "", empty=d["empty"], **ctx)


@bp.route("/<vid>/plano.pdf")
def plano_pdf(vid):
    from plano import generate_plano, service

    version, proposal, project, d = _load(vid)
    if d["empty"]:
        return Response(d["empty"], status=409)
    lines = [ln for ln in _lista(project, d)["lines"] if ln["qty"]]
    comp = service.compute(project, d, lines, _plano_answers(request.args))
    out = BytesIO()
    generate_plano.build(service.pdf_data(project, d, comp), out)
    return Response(out.getvalue(), mimetype="application/pdf",
                    headers={"Content-Disposition": f'inline; filename="{_safe(project.get("client_name"))}_Plano_de_taller.pdf"'})
