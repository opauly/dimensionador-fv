"""Equipment catalog CRUD (Paneles/Inversores/Baterías/Controladores/Monitoreo)
— a generic engine since all five share the same shape: brand+model
identity, a cost+IVA block, notes, and duplicate detection on brand+model.
Field lists and payload-building stay per-type (bespoke, not derived) so
the exact "0 means None" semantics from pages/05_admin.py's Streamlit
forms are preserved faithfully rather than guessed at generically.
"""
from __future__ import annotations

from flask import abort, redirect, render_template, request, url_for

IVA_OPTIONS = [(0.0, "0% (exento)"), (0.13, "13%")]


def _usd(v):
    return f"${v:,.0f}" if isinstance(v, (int, float)) else "—"


def _pct(v):
    return f"{v * 100:.0f}%" if isinstance(v, (int, float)) else "—"


def _day(v):
    return str(v)[:10] if v else "—"


def _src(v):
    return (v[:34] + "…") if isinstance(v, str) and len(v) > 35 else (v or "—")


_PRICE_COLS = [("price_updated_at", "Actualizado", _day), ("price_source", "Fuente del precio", _src)]

PANEL_COLS = [("wp", "Wp", None), ("voc", "Voc", None), ("vmp", "Vmp", None),
              ("isc", "Isc", None), ("cost_usd", "Costo", _usd), ("cost_iva_rate", "IVA", _pct)] + _PRICE_COLS
INVERTER_COLS = [("kw", "kW", None), ("type", "Tipo", None), ("phase", "Fase", None),
                  ("mppt_channels", "MPPT", None), ("cost_usd", "Costo", _usd), ("cost_iva_rate", "IVA", _pct)] + _PRICE_COLS
BATTERY_COLS = [("chemistry", "Química", None), ("capacity_kwh", "kWh", None), ("voltage_v", "V", None),
                ("cycles", "Ciclos", None), ("cost_usd", "Costo", _usd), ("cost_iva_rate", "IVA", _pct)] + _PRICE_COLS
CC_COLS = [("type", "Tipo", None), ("vin_max", "Vin máx", None), ("imax_out", "Imax salida", None),
           ("cost_usd", "Costo", _usd), ("cost_iva_rate", "IVA", _pct)] + _PRICE_COLS
MONITORING_COLS = [("compatible_with", "Compatible con", None),
                    ("cost_usd", "Costo", _usd), ("cost_iva_rate", "IVA", _pct)] + _PRICE_COLS


def _f(form, key, default=None):
    """Parse a form field as float; None/blank -> default."""
    raw = (form.get(key) or "").strip()
    if not raw:
        return default
    try:
        return float(raw)
    except ValueError:
        return default


def _fo(form, key):
    """Parse as float, but 0/blank collapses to None (matches `x or None`)."""
    v = _f(form, key, 0)
    return v or None


def _i(form, key, default=0):
    v = _f(form, key, default)
    return int(v) if v is not None else default


# ── per-type field specs (for rendering the form) + payload builders ──────────

def _panel_fields(src):
    return [
        {"key": "brand", "label": "Marca *", "type": "text", "value": src.get("brand", "")},
        {"key": "model", "label": "Modelo *", "type": "text", "value": src.get("model", "")},
        {"key": "wp", "label": "Potencia (Wp) *", "type": "number", "step": "5", "value": src.get("wp", "")},
        {"key": "voc", "label": "Voc (V)", "type": "number", "step": "0.01", "value": src.get("voc", "")},
        {"key": "vmp", "label": "Vmp (V)", "type": "number", "step": "0.01", "value": src.get("vmp", "")},
        {"key": "isc", "label": "Isc (A)", "type": "number", "step": "0.01", "value": src.get("isc", "")},
        {"key": "imp", "label": "Imp (A)", "type": "number", "step": "0.01", "value": src.get("imp", "")},
        {"key": "temp_coeff_pmax", "label": "Coef. temp. Pmax (%/°C)", "type": "number", "step": "0.001",
         "value": src.get("temp_coeff_pmax", -0.35)},
        {"key": "max_series_fuse_a", "label": "Fusible máx. en serie / protección (A)", "type": "number", "step": "1", "value": src.get("max_series_fuse_a", ""),
         "help": "Del datasheet del módulo; aplica también a un breaker en serie. Vacío = no se verifica."},
        {"key": "width_m", "label": "Ancho (m)", "type": "number", "step": "0.0001", "value": src.get("width_m", "")},
        {"key": "height_m", "label": "Alto (m)", "type": "number", "step": "0.0001", "value": src.get("height_m", "")},
        {"key": "warranty_product_yr", "label": "Garantía producto (años)", "type": "number", "step": "1",
         "value": src.get("warranty_product_yr", 12)},
        {"key": "warranty_power_yr", "label": "Garantía potencia (años)", "type": "number", "step": "1",
         "value": src.get("warranty_power_yr", 25)},
        {"key": "datasheet_path", "label": "Datasheet (ruta en el almacenamiento)", "type": "text", "value": src.get("datasheet_path", "") or "",
         "help": "Archivo en el bucket privado solar-tool, p. ej. datasheets/inversores/multiplus-ii-120v.pdf."},
    ]


def _panel_payload(form):
    return {
        "brand": form.get("brand", "").strip(), "model": form.get("model", "").strip(),
        "wp": int(_f(form, "wp", 0)), "voc": _fo(form, "voc"), "vmp": _fo(form, "vmp"),
        "isc": _fo(form, "isc"), "imp": _fo(form, "imp"),
        "temp_coeff_pmax": _fo(form, "temp_coeff_pmax"), "max_series_fuse_a": _fo(form, "max_series_fuse_a"),
        "datasheet_path": (form.get("datasheet_path") or "").strip() or None,
        "width_m": _fo(form, "width_m"), "height_m": _fo(form, "height_m"),
        "warranty_product_yr": _i(form, "warranty_product_yr", 12),
        "warranty_power_yr": _i(form, "warranty_power_yr", 25),
    }


def _panel_validate(form):
    if not form.get("brand", "").strip() or not form.get("model", "").strip() or _f(form, "wp", 0) <= 0:
        return "Marca, modelo y potencia son obligatorios."
    return None


def _inverter_fields(src):
    return [
        {"key": "brand", "label": "Marca *", "type": "text", "value": src.get("brand", "")},
        {"key": "model", "label": "Modelo *", "type": "text", "value": src.get("model", "")},
        {"key": "kw", "label": "Potencia continua (kW) * — en W reales a 25 °C, no VA (p. ej. MultiPlus-II 3000 VA = 2.4)", "type": "number", "step": "0.1", "value": src.get("kw", "")},
        {"key": "type", "label": "Tipo", "type": "select", "value": src.get("type", "string_inverter"),
         "options": [("string_inverter", "Inversor de string"), ("microinverter", "Microinversor"), ("hybrid", "Híbrido")]},
        {"key": "phase", "label": "Fase", "type": "select", "value": src.get("phase", "single"),
         "options": [("single", "Monofásico"), ("three", "Trifásico")]},
        {"key": "vmax", "label": "V máx entrada DC (V)", "type": "number", "step": "10", "value": src.get("vmax", "")},
        {"key": "vmin_mppt", "label": "Vmin MPPT (V)", "type": "number", "step": "1", "value": src.get("vmin_mppt", "")},
        {"key": "vmax_mppt", "label": "Vmax MPPT (V)", "type": "number", "step": "1", "value": src.get("vmax_mppt", "")},
        {"key": "imax_mppt", "label": "Imax por MPPT (A)", "type": "number", "step": "0.1", "value": src.get("imax_mppt", "")},
        {"key": "mppt_channels", "label": "Canales MPPT", "type": "number", "step": "1", "value": src.get("mppt_channels", 1)},
        {"key": "output_v", "label": "Tensión salida AC (V)", "type": "number", "step": "1", "value": src.get("output_v", 240)},
        {"key": "ac_output_current_a", "label": "Corriente AC salida continua (A)", "type": "number", "step": "1",
         "value": src.get("ac_output_current_a", "")},
        {"key": "ac_input_current_max_a", "label": "Corriente AC entrada máx. (A)", "type": "number", "step": "1",
         "value": src.get("ac_input_current_max_a", ""),
         "help": "Solo inversores híbridos (passthrough). Dejar en 0 si no aplica."},
        {"key": "ac_out_rated_a", "label": "Corriente nominal salida AC principal (A)", "type": "number", "step": "1",
         "value": src.get("ac_out_rated_a", ""),
         "help": "Con la red presente la salida también lleva el passthrough; es el tope del breaker de salida (MultiPlus-II 5k: 115 A)."},
        {"key": "efficiency_pct", "label": "Eficiencia máxima (%)", "type": "number", "step": "0.1", "value": src.get("efficiency_pct", "")},
        {"key": "cont_w_25c", "label": "Potencia continua a 25 °C (W)", "type": "number", "step": "10", "value": src.get("cont_w_25c", ""),
         "help": "En vatios (el kW del catálogo es la potencia en VA). Define la corriente DC de batería a inversor."},
        {"key": "peak_w", "label": "Potencia pico (W)", "type": "number", "step": "10", "value": src.get("peak_w", "")},
        {"key": "max_ocpd_a", "label": "Breaker AC máximo del fabricante (A)", "type": "number", "step": "1", "value": src.get("max_ocpd_a", ""),
         "help": "Inversores FV: tabla «OCPD/AC breaker size» del datasheet. Vacío = no se verifica."},
        {"key": "dc_fuse_a", "label": "Fusible DC recomendado por el fabricante (A)", "type": "number", "step": "1", "value": src.get("dc_fuse_a", ""),
         "help": "Lado de batería, del manual. Vacío = no se verifica."},
        {"key": "warranty_yr", "label": "Garantía (años)", "type": "number", "step": "1", "value": src.get("warranty_yr", 5)},
        {"key": "datasheet_path", "label": "Datasheet (ruta en el almacenamiento)", "type": "text", "value": src.get("datasheet_path", "") or "",
         "help": "Archivo en el bucket privado solar-tool, p. ej. datasheets/inversores/multiplus-ii-120v.pdf."},
    ]


def _inverter_payload(form):
    return {
        "brand": form.get("brand", "").strip(), "model": form.get("model", "").strip(),
        "kw": _f(form, "kw", 0), "type": form.get("type", "string_inverter"), "phase": form.get("phase", "single"),
        "vmax": _fo(form, "vmax"), "vmin_mppt": _fo(form, "vmin_mppt"), "vmax_mppt": _fo(form, "vmax_mppt"),
        "imax_mppt": _fo(form, "imax_mppt"), "mppt_channels": _i(form, "mppt_channels", 1),
        "output_v": _fo(form, "output_v"), "ac_output_current_a": _fo(form, "ac_output_current_a"),
        "ac_input_current_max_a": _fo(form, "ac_input_current_max_a"),
        "ac_out_rated_a": _fo(form, "ac_out_rated_a"), "efficiency_pct": _fo(form, "efficiency_pct"),
        "cont_w_25c": _fo(form, "cont_w_25c"), "peak_w": _fo(form, "peak_w"), "max_ocpd_a": _fo(form, "max_ocpd_a"),
        "dc_fuse_a": _fo(form, "dc_fuse_a"), "datasheet_path": (form.get("datasheet_path") or "").strip() or None,
        "warranty_yr": _i(form, "warranty_yr", 5),
    }


def _inverter_validate(form):
    if not form.get("brand", "").strip() or not form.get("model", "").strip() or _f(form, "kw", 0) <= 0:
        return "Marca, modelo y potencia son obligatorios."
    return None


def _battery_fields(src):
    return [
        {"key": "brand", "label": "Marca *", "type": "text", "value": src.get("brand", "")},
        {"key": "model", "label": "Modelo *", "type": "text", "value": src.get("model", "")},
        {"key": "chemistry", "label": "Química", "type": "text", "value": src.get("chemistry", "LiFePO4")},
        {"key": "capacity_kwh", "label": "Capacidad (kWh) *", "type": "number", "step": "0.01", "value": src.get("capacity_kwh", "")},
        {"key": "capacity_ah", "label": "Capacidad (Ah)", "type": "number", "step": "0.1", "value": src.get("capacity_ah", "")},
        {"key": "voltage_v", "label": "Voltaje (V) *", "type": "number", "step": "1", "value": src.get("voltage_v", 48)},
        {"key": "dod_pct", "label": "Descarga máxima DoD (%)", "type": "number", "step": "1", "value": src.get("dod_pct", 80)},
        {"key": "cycles", "label": "Ciclos", "type": "number", "step": "100", "value": src.get("cycles", "")},
        {"key": "max_charge_a", "label": "Corriente de carga continua máx. (A)", "type": "number", "step": "1", "value": src.get("max_charge_a", "")},
        {"key": "max_discharge_a", "label": "Corriente de descarga continua máx. (A)", "type": "number", "step": "1", "value": src.get("max_discharge_a", "")},
        {"key": "fuse_a", "label": "Fusible recomendado por batería (A)", "type": "number", "step": "1", "value": src.get("fuse_a", ""),
         "help": "Del manual de la batería (fusible MEGA en el Lynx). Vacío = «por definir» en la lista."},
        {"key": "warranty_yr", "label": "Garantía (años)", "type": "number", "step": "1", "value": src.get("warranty_yr", 10)},
        {"key": "datasheet_path", "label": "Datasheet (ruta en el almacenamiento)", "type": "text", "value": src.get("datasheet_path", "") or "",
         "help": "Archivo en el bucket privado solar-tool, p. ej. datasheets/inversores/multiplus-ii-120v.pdf."},
    ]


def _battery_payload(form):
    return {
        "brand": form.get("brand", "").strip(), "model": form.get("model", "").strip(),
        "chemistry": form.get("chemistry", "").strip() or "LiFePO4",
        "capacity_kwh": _f(form, "capacity_kwh", 0), "capacity_ah": _fo(form, "capacity_ah"),
        "voltage_v": _f(form, "voltage_v", 48), "dod_pct": _i(form, "dod_pct", 80),
        "cycles": _fo(form, "cycles"), "warranty_yr": _i(form, "warranty_yr", 10),
        "max_charge_a": _fo(form, "max_charge_a"), "max_discharge_a": _fo(form, "max_discharge_a"), "fuse_a": _fo(form, "fuse_a"),
        "datasheet_path": (form.get("datasheet_path") or "").strip() or None,
    }


def _battery_validate(form):
    if (not form.get("brand", "").strip() or not form.get("model", "").strip()
            or _f(form, "capacity_kwh", 0) <= 0 or _f(form, "voltage_v", 0) <= 0):
        return "Marca, modelo, capacidad y voltaje son obligatorios."
    return None


def _cc_fields(src):
    return [
        {"key": "brand", "label": "Marca *", "type": "text", "value": src.get("brand", "")},
        {"key": "model", "label": "Modelo *", "type": "text", "value": src.get("model", "")},
        {"key": "type", "label": "Tipo *", "type": "select", "value": src.get("type", "MPPT"),
         "options": [("MPPT", "MPPT"), ("PWM", "PWM")]},
        {"key": "vin_max", "label": "Vin máx (V) *", "type": "number", "step": "1", "value": src.get("vin_max", "")},
        {"key": "vout", "label": "Vout (V)", "type": "number", "step": "1", "value": src.get("vout", "")},
        {"key": "imax_in", "label": "Imax entrada (A) *", "type": "number", "step": "0.1", "value": src.get("imax_in", "")},
        {"key": "imax_out", "label": "Imax salida (A)", "type": "number", "step": "0.1", "value": src.get("imax_out", "")},
        {"key": "datasheet_path", "label": "Datasheet (ruta en el almacenamiento)", "type": "text", "value": src.get("datasheet_path", "") or "",
         "help": "Se llena solo al importar un PDF; también puedes escribirla."},
    ]


def _cc_payload(form):
    return {
        "brand": form.get("brand", "").strip(), "model": form.get("model", "").strip(),
        "type": form.get("type", "MPPT"), "vin_max": _f(form, "vin_max", 0), "vout": _fo(form, "vout"),
        "imax_in": _f(form, "imax_in", 0), "imax_out": _fo(form, "imax_out"),
        "datasheet_path": (form.get("datasheet_path") or "").strip() or None,
    }


def _cc_validate(form):
    if (not form.get("brand", "").strip() or not form.get("model", "").strip()
            or _f(form, "vin_max", 0) <= 0 or _f(form, "imax_in", 0) <= 0):
        return "Marca, modelo, Vin máx e Imax entrada son obligatorios."
    return None


def _monitoring_fields(src):
    return [
        {"key": "brand", "label": "Marca *", "type": "text", "value": src.get("brand", "")},
        {"key": "model", "label": "Modelo *", "type": "text", "value": src.get("model", "")},
        {"key": "compatible_with", "label": "Compatible con", "type": "text", "value": src.get("compatible_with", ""),
         "help": "Ej.: Victron Cerbo GX, Victron Ekrano GX"},
        {"key": "datasheet_path", "label": "Datasheet (ruta en el almacenamiento)", "type": "text", "value": src.get("datasheet_path", "") or "",
         "help": "Se llena solo al importar un PDF; también puedes escribirla."},
    ]


def _monitoring_payload(form):
    return {
        "brand": form.get("brand", "").strip(), "model": form.get("model", "").strip(),
        "compatible_with": form.get("compatible_with", "").strip() or None,
        "datasheet_path": (form.get("datasheet_path") or "").strip() or None,
    }


def _monitoring_validate(form):
    if not form.get("brand", "").strip() or not form.get("model", "").strip():
        return "Marca y modelo son obligatorios."
    return None


def _specs():
    """Built lazily (not at import time) so the equipment_db imports stay local,
    matching the rest of this app's lazy-import convention."""
    from database.equipment_db import (
        delete_battery, delete_charge_controller, delete_inverter,
        delete_monitoring_device, delete_panel, list_batteries,
        list_charge_controllers, list_inverters, list_monitoring_devices,
        list_panels, upsert_battery, upsert_charge_controller, upsert_inverter,
        upsert_monitoring_device, upsert_panel,
    )
    return {
        "paneles": dict(list_fn=list_panels, upsert_fn=upsert_panel, delete_fn=delete_panel,
                         kind_label="panel", fields_fn=_panel_fields, payload_fn=_panel_payload,
                         validate_fn=_panel_validate, display_cols=PANEL_COLS),
        "inversores": dict(list_fn=list_inverters, upsert_fn=upsert_inverter, delete_fn=delete_inverter,
                            kind_label="inversor", fields_fn=_inverter_fields, payload_fn=_inverter_payload,
                            validate_fn=_inverter_validate, display_cols=INVERTER_COLS),
        "baterias": dict(list_fn=list_batteries, upsert_fn=upsert_battery, delete_fn=delete_battery,
                          kind_label="batería", fields_fn=_battery_fields, payload_fn=_battery_payload,
                          validate_fn=_battery_validate, display_cols=BATTERY_COLS),
        "controladores": dict(list_fn=list_charge_controllers, upsert_fn=upsert_charge_controller,
                               delete_fn=delete_charge_controller, kind_label="controlador de carga",
                               fields_fn=_cc_fields, payload_fn=_cc_payload, validate_fn=_cc_validate,
                               display_cols=CC_COLS),
        "monitoreo": dict(list_fn=list_monitoring_devices, upsert_fn=upsert_monitoring_device,
                           delete_fn=delete_monitoring_device, kind_label="equipo de monitoreo",
                           fields_fn=_monitoring_fields, payload_fn=_monitoring_payload,
                           validate_fn=_monitoring_validate, display_cols=MONITORING_COLS),
    }


def _find_duplicate(items, brand, model, exclude_id=None):
    b, m = (brand or "").strip().lower(), (model or "").strip().lower()
    if not b or not m:
        return None
    for it in items:
        if exclude_id and it.get("id") == exclude_id:
            continue
        if (it.get("brand") or "").strip().lower() == b and (it.get("model") or "").strip().lower() == m:
            return it
    return None


def render_equipos_panel(sub, request):
    spec = _specs()[sub]
    add = request.args.get("add") == "1"
    edit_id = request.args.get("edit")

    items = spec["list_fn"]()
    existing = next((it for it in items if it["id"] == edit_id), None) if edit_id else None

    form_mode = None
    if add:
        form_mode = "add"
    elif existing:
        form_mode = "edit"

    return _render(spec, sub, items, form_mode, existing, error=None, dup=None)


def _display_rows(spec, items):
    rows = []
    for it in items:
        row = {"id": it["id"], "brand": it.get("brand"), "model": it.get("model"), "datasheet_path": it.get("datasheet_path")}
        for key, label, fmt in spec["display_cols"]:
            v = it.get(key)
            row[key] = fmt(v) if fmt else v
        rows.append(row)
    return rows


def _render(spec, sub, items, form_mode, existing, error, dup, pending_form=None):
    return render_template(
        "admin/_equip_panel.html", sub=sub, kind_label=spec["kind_label"],
        items=_display_rows(spec, items), form_mode=form_mode, existing=existing or {},
        fields=spec["fields_fn"](existing or {}), iva_options=IVA_OPTIONS,
        display_cols=[{"key": k, "label": l} for k, l, _ in spec["display_cols"]],
        cost_usd=(existing or {}).get("cost_usd", ""), cost_iva_rate=(existing or {}).get("cost_iva_rate") or 0.0,
        notes=(existing or {}).get("notes", "") or "", error=error, dup=dup, pending_form=pending_form,
    )


# ── "Extraer de datasheet": a PDF -> the catalog form, prefilled (ported from the Streamlit admin) ─────────────

_PARSERS = {"paneles": "parse_panel_datasheet", "inversores": "parse_inverter_datasheet", "baterias": "parse_battery_datasheet",
            "controladores": "parse_charge_controller_datasheet", "monitoreo": "parse_monitoring_datasheet"}
_MAX_PDF_BYTES = 20 * 1024 * 1024
_BUCKET = "solar-tool"


def _storage_name(name: str) -> str:
    """ASCII-safe storage key part (Supabase rejects accents and spaces in a key)."""
    import re
    import unicodedata

    base = unicodedata.normalize("NFKD", name or "datasheet").encode("ascii", "ignore").decode("ascii")
    base = re.sub(r"[^A-Za-z0-9._-]+", "_", base).strip("._") or "datasheet"
    return base if base.lower().endswith(".pdf") else base + ".pdf"


def _variant_label(sub, v):
    bits = [f"{v.get('brand') or ''} {v.get('model') or ''}".strip()]
    for key, unit in (("wp", " Wp"), ("kw", " kW"), ("capacity_kwh", " kWh"), ("imax_out", " A")):
        if v.get(key) not in (None, ""):
            bits.append(f"{v[key]}{unit}")
    return " · ".join(bits)


def _clean_variant(v: dict) -> dict:
    """Drop what the model could not find (null) so the form shows blanks, not the text 'None'."""
    return {k: val for k, val in (v or {}).items() if val not in (None, "")}


def register_extract(bp):
    @bp.route("/equipos/<sub>/extraer", methods=["POST"])
    def equipos_extraer(sub):
        """Upload a datasheet PDF: store it, let Claude read the specs, show the variants found."""
        import json

        specs = _specs()
        if sub not in specs or sub not in _PARSERS:
            abort(404)
        spec = specs[sub]
        f = request.files.get("pdf")
        data = f.read() if f else b""
        error = None
        if not data:
            error = "Elige un PDF."
        elif not data.startswith(b"%PDF"):
            error = "El archivo no es un PDF."
        elif len(data) > _MAX_PDF_BYTES:
            error = "El PDF pesa más de 20 MB."
        variants = []
        if not error:
            from calculations import datasheet_parser as DP

            try:
                variants = getattr(DP, _PARSERS[sub])(data)
            except Exception as exc:                      # AI / network / bad JSON: report, never 500
                error = f"No se pudo leer el datasheet: {exc}"
        path = None
        if not error:
            import hashlib

            from database.supabase_client import get_client

            path = f"datasheets/{sub}/{hashlib.sha1(data).hexdigest()[:8]}-{_storage_name(f.filename)}"
            try:
                get_client().storage.from_(_BUCKET).upload(
                    path=path, file=data, file_options={"content-type": "application/pdf", "upsert": "true"})
            except Exception as exc:
                error = f"Se leyó el datasheet pero no se pudo guardar el PDF: {exc}"
        if error:
            return render_template("admin/_equip_extract.html", sub=sub, kind_label=spec["kind_label"], error=error, variants=[], path=None)
        rows = [{"label": _variant_label(sub, v), "json": json.dumps(_clean_variant(v), ensure_ascii=False)} for v in variants]
        return render_template("admin/_equip_extract.html", sub=sub, kind_label=spec["kind_label"], error=None, variants=rows, path=path,
                               filename=f.filename)

    @bp.route("/equipos/<sub>/extraer/usar", methods=["POST"])
    def equipos_extraer_usar(sub):
        """The chosen variant opens the usual 'Nuevo' form, prefilled; saving goes through equipos_save
        (duplicate check included), so nothing reaches the catalog until the engineer reviews and saves."""
        import json

        specs = _specs()
        if sub not in specs or sub not in _PARSERS:
            abort(404)
        spec = specs[sub]
        try:
            variant = json.loads(request.form.get("variant") or "{}")
        except ValueError:
            variant = {}
        variant["datasheet_path"] = request.form.get("datasheet_path") or None
        existing = {k: v for k, v in variant.items() if v not in (None, "")}
        return _render(spec, sub, spec["list_fn"](), "add", existing, error=None, dup=None)

    @bp.route("/equipos/datasheet")
    def equipos_datasheet():
        """Open a stored datasheet through a short-lived signed URL (the bucket is private)."""
        path = request.args.get("path", "")
        if not path.startswith("datasheets/") or ".." in path:
            abort(404)
        from database.supabase_client import get_client

        try:
            url = get_client().storage.from_(_BUCKET).create_signed_url(path, 600)
            return redirect(url.get("signedURL") or url.get("signedUrl"))
        except Exception:
            abort(404)


def register(bp):
    register_extract(bp)
    @bp.route("/equipos/<sub>/save", methods=["POST"])
    def equipos_save(sub):
        specs = _specs()
        if sub not in specs:
            abort(404)
        spec = specs[sub]
        form = request.form
        edit_id = form.get("id") or None

        error = spec["validate_fn"](form)
        if error:
            existing = {**form.to_dict(), "id": edit_id, "cost_usd": form.get("cost_usd"),
                        "cost_iva_rate": float(form.get("cost_iva_rate") or 0.0)}
            return _render(spec, sub, spec["list_fn"](), "edit" if edit_id else "add", existing,
                           error=error, dup=None)

        payload = spec["payload_fn"](form)
        payload["cost_usd"] = _fo(form, "cost_usd")
        payload["cost_iva_rate"] = float(form.get("cost_iva_rate") or 0.0)
        payload["notes"] = form.get("notes", "").strip() or None
        if edit_id:
            payload["id"] = edit_id

        confirm_overwrite = form.get("confirm_overwrite") == "1"
        dup = _find_duplicate(spec["list_fn"](), payload["brand"], payload["model"], exclude_id=edit_id)
        if dup and not confirm_overwrite:
            return _render(spec, sub, spec["list_fn"](), "dup_confirm", payload,
                           error=None, dup=dup, pending_form=form)
        if dup and confirm_overwrite:
            payload["id"] = dup["id"]

        # A hand-edited price restarts the "last updated" clock (proforma
        # imports stamp their own date + source in pricing/apply.py).
        old = next((it for it in spec["list_fn"]() if it["id"] == payload.get("id")), None)
        if old is None or old.get("cost_usd") != payload["cost_usd"]:
            from datetime import date

            payload["price_updated_at"] = date.today().isoformat()
            payload["price_source"] = "Manual (Admin)"

        spec["upsert_fn"](payload)
        return redirect(url_for("admin.sub_view", section="equipos", sub=sub))

    @bp.route("/equipos/<sub>/<item_id>/delete", methods=["POST"])
    def equipos_delete(sub, item_id):
        specs = _specs()
        if sub not in specs:
            abort(404)
        specs[sub]["delete_fn"](item_id)
        return redirect(url_for("admin.sub_view", section="equipos", sub=sub))
