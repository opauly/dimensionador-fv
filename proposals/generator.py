"""
WeasyPrint PDF generator: data dict → Jinja2 HTML → PDF bytes → Supabase Storage. Phase 1.

Templates (proposals/templates/):
    grid_zero_es.html  — Grid Zero, Spanish
    grid_zero_en.html  — Grid Zero, English
    off_grid_es.html   — Off-Grid / Hybrid, Spanish
    off_grid_en.html   — Off-Grid / Hybrid, English
"""
from __future__ import annotations
from pathlib import Path
from datetime import date as dt

import weasyprint
from jinja2 import Environment, FileSystemLoader

TEMPLATE_DIR = Path(__file__).parent / "templates"


# ── formatters ───────────────────────────────────────────────────────────────

def _qty(v) -> str:
    """
    Format a cost-line quantity for display.

    Off-Grid stores quantities as floats while Grid Zero stores ints, so a
    plain str() rendered "4.0 paneles" on one system type and "5" on the
    other. Integral values always render without a decimal; a genuinely
    fractional quantity keeps it.
    """
    if v is None:
        return "–"
    try:
        f = float(v)
    except (TypeError, ValueError):
        return str(v)
    return str(int(f)) if f == int(f) else f"{f:g}"


def _site_location(site: dict) -> str:
    """"City, Province" from a wizard site dict, skipping whichever is missing."""
    parts = [str(site.get(k) or "").strip() for k in ("city", "province")]
    return ", ".join(p for p in parts if p)


def _crc(v: float) -> str:
    return f"₡{int(round(v)):,}"

def _usd(v: float, d: int = 2) -> str:
    return f"${v:,.{d}f}"

def _kwh(v: float, d: int = 2) -> str:
    return f"{v:,.{d}f}"

def _pct(v: float, d: int = 2) -> str:
    return f"{v:.{d}f}%"


# ── hardcoded reference data (María José Castro — Grid Zero) ─────────────────
# Used for Phase 1 testing. Phase 2 replaces this with live wizard data.

MARIA_JOSE_DATA: dict = {
    "date": "1/7/2026",
    "client": {
        "name": "María José Castro",
        "location": "Atenas, Alajuela",
        "nise": "N/A",
    },
    "system_type_label": "Grid Zero",
    "intro_lines": [
        (
            "Esta propuesta se basa en la facturación eléctrica mensual aproximada según el "
            "detalle de cargas de los planos eléctricos. Propone un sistema de energía solar "
            "conectado a la red pero sin entrega de excedentes de energía (grid-zero). "
            "El diseño propuesto no incluye sistemas de respaldo de energía."
        ),
    ],
    "billing_avg": {
        "consumption_kwh": 1475.00,
        "bill_crc": 157874.0,
        "generation_kwh": 1262.08,
        "new_consumption_kwh": 520.86,
        "new_bill_crc": 51681.0,
        "savings_crc": 106192.0,
    },
    "benefits": {
        "savings_year1_usd": 2798.81,
        "savings_25yr_usd": 127873.25,
        "irr_pct": 22.92,
        "roi_years": 5.48,
        "avg_monthly_savings_usd": 233.23,
        "pct_savings": 67.26,
    },
    "benefits_notes_es": (
        "No se considera la entrega de excedentes de energía a la red eléctrica."
    ),
    "benefits_notes_en": (
        "Excess energy delivered to the grid is not considered."
    ),
    "cost_items": [
        {"item": "Paneles solares",               "item_en": "Solar panels",               "qty": 16,   "specs": "JA Solar 620 W",                                                                    "total": 1760.00},
        {"item": "Inversores",                     "item_en": "Inverters",                  "qty": 1,    "specs": "Fronius Primo 10.0-1 US",                                                           "total": 3000.00},
        {"item": "Permiso de Interconexión",       "item_en": "Interconnection Permit",     "qty": None, "specs": "Requerido por el Reglamento de Generación Distribuida",                             "specs_en": "Required by the Distributed Generation Regulation",       "total": 1000.00},
        {"item": "Diseño Eléctrico y Administración", "item_en": "Electrical Design & Management", "qty": None, "specs": "Estudios preliminares, diseño eléctrico, inspección del sitio y gestión",  "specs_en": "Preliminary studies, electrical design, site inspection and management", "total": 4350.00},
        {"item": "Mano de obra",                   "item_en": "Labor",                      "qty": None, "specs": "Instalación y costos relacionados con la obra",                                     "specs_en": "Installation and costs related to the project",            "total": 2500.00},
        {"item": "Materiales eléctricos",          "item_en": "Electrical materials",       "qty": None, "specs": "Materiales eléctricos y montaje solar",                                            "specs_en": "Electrical materials and solar mounting",                  "total": 2900.00},
        {"item": "Costos de hospedaje",            "item_en": "Accommodation costs",        "qty": None, "specs": "2 semanas de mano de obra",                                                        "specs_en": "2 weeks of labor",                                         "total": 1500.00},
        {"item": "Transporte de equipo",           "item_en": "Equipment transport",        "qty": None, "specs": "San José - Guanacaste",                                                            "specs_en": "San José - Guanacaste",                                    "total": 500.00},
        {"item": "Sistema de monitoreo remoto",    "item_en": "Remote monitoring system",   "qty": 1,    "specs": "Fronius Smart Meter",                                                               "total": 600.00},
    ],
    # subtotal_usd/iva_usd pinned to total_usd/0 — total_usd is the validated
    # María José Castro reference figure (CONTEXT.md), not derived math here.
    "subtotal_usd": 18110.00,
    "iva_usd": 0.0,
    "total_usd": 18110.00,
    "technical": {
        "system_kw": 9.92,
        "area_m2": 32,
        "panel_count": 16,
        "inverter_count": 1,
    },
    "cost_per_wp": 1.81,
    "warranty_inverter_years": "5 años",
    "warranty_inverter_years_en": "5 years",
    "payment_notes_es": [
        "Solicitamos un pago inicial del 70% por adelantado y el 30% restante contra entrega del proyecto",
        "Duración estimada: 21 días después del pago inicial",
        "Se entrega factura electrónica por el monto total",
        "Los pagos se realizan mediante transferencia bancaria a la siguiente cuenta:",
    ],
    "payment_notes_en": [
        "We request an initial payment of 70% in advance and the remaining 30% upon project delivery",
        "Estimated duration: 21 days after initial payment",
        "An electronic invoice is provided for the full amount",
        "Payments are made via bank transfer to the following account:",
    ],
    "bank_local_lines": [
        "Banco: BAC San José (USD)",
        "Beneficiario: Pauly y Compañía Ingenieros y Arquitectos S.A.",
        "IBAN: CR94010200009461058148",
        "Cédula Jurídica: 3-101-798034",
        "Correo: facturas@paulyco.com",
    ],
    "bank_intl_lines": [
        "Formato: MT103",
        "Campo: 57",
        "Transferir a: Banco BAC San José",
        "Swift: BSNJCRSJ",
        "Dirección: Calle 0 Avenidas 3 y 5, San José, Costa Rica",
        "Nombre Completo del Beneficiario: Pauly y Compañía Ingenieros y Arquitectos",
        "IBAN del Beneficiario: CR94010200009461058148",
    ],
    "bank_local_lines_en": [
        "Bank: BAC San José (USD)",
        "Beneficiary: Pauly y Compañía Ingenieros y Arquitectos S.A.",
        "IBAN: CR94010200009461058148",
        "Tax ID: 3-101-798034",
        "Email: facturas@paulyco.com",
    ],
    "bank_intl_lines_en": [
        "Format: MT103",
        "Field: 57",
        "Transfer to: Banco BAC San José",
        "Swift: BSNJCRSJ",
        "Address: Calle 0 Avenidas 3 y 5, San José, Costa Rica",
        "Full Beneficiary Name: Pauly y Compañía Ingenieros y Arquitectos",
        "Beneficiary IBAN: CR94010200009461058148",
    ],
    "company": {
        "contact_name": "Ing. Oscar Pauly Calvo",
        "contact_title": "Gerente de Proyecto",
        "contact_title_en": "Project Manager",
        "license": "IE-30111",
        "phone": "+506 7104-8046",
        "email": "info@paulyco.com",
        "website": "www.paulyco.com",
    },
    "validity_days": 15,
}


# ── hardcoded reference data (Jorge Ramírez — Off-Grid) ──────────────────────
# Used for the sample-PDF test panel (Cotizaciones page). Matches the
# validation reference numbers in CONTEXT.md ("Off-Grid — Jorge Ramírez").

JORGE_RAMIREZ_DATA: dict = {
    "date": "1/7/2026",
    "client": {
        "name": "Jorge Ramírez",
        "location": "Guanacaste, Costa Rica",
        "nise": "N/A",
    },
    "system_type_label": "Off-Grid",
    "intro_lines": [
        (
            "Esta propuesta presenta un sistema solar aislado (off-grid) diseñado para "
            "cubrir el consumo diario estimado de la vivienda de forma independiente de "
            "la red eléctrica nacional, incluyendo banco de baterías para autonomía "
            "nocturna y de respaldo."
        ),
    ],
    "cost_items": [
        {"item": "Paneles solares",              "item_en": "Solar panels",              "qty": 8, "specs": "JA Solar 620 W",                     "total": 1840.00},
        {"item": "Inversor/cargador",             "item_en": "Inverter/charger",          "qty": 1, "specs": "Victron MultiPlus-II 48/5000/70-50", "total": 2400.00},
        {"item": "Baterías",                      "item_en": "Batteries",                 "qty": 2, "specs": "Pylontech US5000C 4.8 kWh",          "total": 3200.00},
        {"item": "Controlador de carga",          "item_en": "Charge controller",         "qty": 1, "specs": "Victron SmartSolar MPPT 250/100",    "total": 650.00},
        {"item": "Estructura de montaje",         "item_en": "Mounting structure",        "qty": None, "specs": "Estructura para techo",            "specs_en": "Roof mounting structure", "total": 500.00},
        {"item": "Materiales eléctricos",         "item_en": "Electrical materials",      "qty": None, "specs": "Cableado, protecciones y BOS",     "specs_en": "Wiring, protection devices and BOS", "total": 700.00},
        {"item": "Mano de obra",                  "item_en": "Labor",                     "qty": None, "specs": "Instalación y costos relacionados con la obra", "specs_en": "Installation and related project costs", "total": 800.00},
        {"item": "Diseño y gestión",               "item_en": "Design & management",       "qty": None, "specs": "Estudios preliminares y gestión del proyecto", "specs_en": "Preliminary studies and project management", "total": 230.00},
    ],
    # subtotal_usd/iva_usd pinned to total_usd/0 — total_usd is the validated
    # Jorge Ramírez reference figure (CONTEXT.md), not derived math here.
    "subtotal_usd": 10320.00,
    "iva_usd": 0.0,
    "total_usd": 10320.00,
    "technical": {
        "system_kw": 5.0,
        "area_m2": 16,
        "daily_generation_kwh": 6.38,
        "battery_kwh": 9.60,
        "discharge_pct": 66.46,
    },
    "cost_per_wp": 2.06,
    "warranty_inverter_years": "5 años",
    "warranty_inverter_years_en": "5 years",
    "warranty_battery_years": "10 años",
    "warranty_battery_years_en": "10 years",
    "payment_notes_es": [
        "Solicitamos un pago inicial del 70% por adelantado y el 30% restante contra entrega del proyecto",
        "Duración estimada: 15 días después del pago inicial",
        "Se entrega factura electrónica por el monto total",
        "Los pagos se realizan mediante transferencia bancaria a la siguiente cuenta:",
    ],
    "payment_notes_en": [
        "We request an initial payment of 70% in advance and the remaining 30% upon project delivery",
        "Estimated duration: 15 days after initial payment",
        "An electronic invoice is provided for the full amount",
        "Payments are made via bank transfer to the following account:",
    ],
    "bank_local_lines": MARIA_JOSE_DATA["bank_local_lines"],
    "bank_intl_lines": MARIA_JOSE_DATA["bank_intl_lines"],
    "bank_local_lines_en": MARIA_JOSE_DATA["bank_local_lines_en"],
    "bank_intl_lines_en": MARIA_JOSE_DATA["bank_intl_lines_en"],
    "company": MARIA_JOSE_DATA["company"],
    "validity_days": 15,
}


# ── hardcoded reference data (Hybrid variant of Jorge Ramírez) ───────────────
# Same off_grid template/context shape; only the label and intro copy differ.

HYBRID_DATA: dict = {
    **JORGE_RAMIREZ_DATA,
    "client": {
        "name": "Jorge Ramírez (Híbrido)",
        "location": "Guanacaste, Costa Rica",
        "nise": "N/A",
    },
    "system_type_label": "Híbrido",
    "intro_lines": [
        (
            "Esta propuesta presenta un sistema solar híbrido: conectado a la red "
            "eléctrica nacional para uso normal, con banco de baterías de respaldo "
            "para continuar operando durante interrupciones del suministro."
        ),
    ],
}


# ── context builder ──────────────────────────────────────────────────────────

def _roof_fit(blob: dict, is_off_grid: bool, panel_count: int, panel: dict):
    if not is_off_grid:
        return None
    from calculations.design_targets import roof_fit_from_blob

    return roof_fit_from_blob(blob, panel_count, panel)


def _typical_min_soc(blob: dict, system_kw: float, total_kwh: float, daily_kwh: float, reserve_pct: float) -> float | None:
    """Lowest battery level of a normal day (median), replaying this system against the fleet's real sun and load patterns.
    None when the fleet dataset isn't ready or can't support it (the PDF then simply omits the figure)."""
    from calculations import fleet_simulation as fs

    if system_kw <= 0 or total_kwh <= 0 or daily_kwh <= 0:
        return None
    ds = fs.get_dataset()
    if ds is None or not ds.get("k"):
        return None
    site = blob.get("site") or {}
    zone = fs.nearest_zone(ds, site.get("lat"), site.get("lon"))
    if zone:                                            # the site's climate zone, 5 real years
        ev = fs.evaluate_zone(ds, zone, daily_kwh, system_kw, total_kwh)
        if ev:
            return float(ev["soc_typ_pct"])
    res = fs.design(ds, daily_kwh, system_kw, reserve_pct=reserve_pct, compare_batteries={"installed": total_kwh})
    return float(res["compare"][0]["soc_typ_pct"]) if res else None


def _autonomy_figures(blob: dict, is_off_grid: bool, system_type: str, battery: dict, battery_bank: dict,
                      consumption: dict, monthly_coverage: dict, system_kw: float = 0.0) -> dict:
    """Usable battery energy, days of autonomy with no sun (Off-Grid) and the worst month's solar coverage of the load (Off-Grid),
    for the PDF's second technical table. Any figure that cannot be computed is None and simply not shown."""
    out = {"usable_kwh": None, "autonomy_days": None, "worst_month_cov": None, "typical_min_soc": None}
    if not is_off_grid:
        return out
    try:
        from calculations import design_targets as dt

        total = float(battery_bank.get("total_kwh_installed") or 0)
        reserve = float(((blob.get("objectives") or {}).get("goals") or {}).get("reserve_soc_pct") or 25.0)
        window = min(100.0 - reserve, float(battery.get("dod_pct") or 80.0))
        if total > 0:
            out["usable_kwh"] = total * window / 100.0
            if system_type == "off_grid":
                out["autonomy_days"] = dt.offgrid_autonomy_days_achieved(total, float(consumption.get("daily_kwh") or 0), window)
                try:
                    out["typical_min_soc"] = _typical_min_soc(blob, float(system_kw or 0), total, float(consumption.get("daily_kwh") or 0), reserve)
                except Exception:                       # noqa: BLE001 — fleet figure is optional
                    pass
        if system_type == "off_grid":
            gen, con = monthly_coverage.get("generation"), monthly_coverage.get("consumption")
            if gen and con and len(gen) == 12 and len(con) == 12:
                out["worst_month_cov"] = min(g / c for g, c in zip(gen, con) if c > 0)
    except Exception:                                   # noqa: BLE001 — extra figures, never block the PDF
        pass
    return out


def _short_load_name(name: str, limit: int = 38) -> str:
    """Load name for a one-line note: parenthetical dropped, cut at a word boundary."""
    base = (name or "").split("(")[0].strip()
    if len(base) <= limit:
        return base
    cut = base[:limit].rsplit(" ", 1)[0].split()
    while len(cut) > 1 and cut[-1].lower() in {"con", "de", "del", "para", "y", "e", "with", "of", "for", "and"}:
        cut.pop()
    return " ".join(cut)


def _scope_block(consumption: dict, system_type: str, language: str = "es") -> tuple[dict | None, dict | None]:
    """Off-Grid and Hybrid: the box beside the monthly chart — the loads the system was sized for / backs up (biggest ones
    by daily energy, with hours when a load is 1 kW or more). Built only from the client's own load list, nothing fixed.
    Returns (es, en); (None, None) for Grid Zero or when no per-load profile exists."""
    if system_type not in ("off_grid", "hybrid"):
        return None, None
    lines = [r for r in ((consumption.get("profile") or {}).get("lines") or []) if float(r.get("estimated_kwh_day") or 0) > 0]
    daily = float(consumption.get("daily_kwh") or 0)
    if not lines or daily <= 0:
        return None, None
    lines.sort(key=lambda r: -float(r["estimated_kwh_day"]))
    top, rest = lines[:8], lines[8:]
    compact_n = 6                                       # rows kept when the PDF needs its compact pass (generate_pdf)

    # Load names are free text (usually Spanish): put the ones shown into the PDF's language (one cached AI call; unchanged on failure).
    from ai.load_names import translate_names

    short = [_short_load_name(r.get("load_name", ""), 34) for r in top]
    names_by_lang = {language: translate_names(short, language)} if language in ("es", "en") else {}

    def rows(es: bool) -> list[dict]:
        out = []
        for i, r in enumerate(top):
            name = names_by_lang.get("es" if es else "en", short)[i]
            hrs = float(r.get("duty_hours_day") or 0)
            if float(r.get("connected_power_kw") or 0) >= 1.0 and hrs > 0:
                name += f" ({f'{hrs:.1f}'.rstrip('0').rstrip('.')} h/{'día' if es else 'day'})"
            out.append({"name": name, "kwh": f"{float(r['estimated_kwh_day']):.1f}"})
        return out

    def more(es: bool, keep: int = 8):
        tail = lines[keep:]
        if not tail:
            return None
        n, kwh = len(tail), sum(float(r["estimated_kwh_day"]) for r in tail)
        return (f"+ {n} cargas pequeñas" if es else f"+ {n} small loads"), f"{kwh:.1f}"

    hy = system_type == "hybrid"
    es = {"title": "CARGAS RESPALDADAS" if hy else "CARGAS CONTEMPLADAS",
          "sized": (f"Cargas con respaldo: {daily:.1f} kWh/día" if hy else f"Consumo diario: {daily:.2f} kWh/día"),
          "col_load": "Carga", "rows": rows(True), "more": more(True), "unit": "kWh/día"}
    es["rows_compact"], es["more_compact"] = es["rows"][:compact_n], more(True, compact_n)
    en = {"title": "BACKED-UP LOADS" if hy else "LOADS COVERED",
          "sized": (f"Backed-up loads: {daily:.1f} kWh/day" if hy else f"Daily consumption: {daily:.2f} kWh/day"),
          "col_load": "Load", "rows": rows(False), "more": more(False), "unit": "kWh/day"}
    en["rows_compact"], en["more_compact"] = en["rows"][:compact_n], more(False, compact_n)
    return es, en


def _roof_fit_fmt(rf: dict | None):
    """Roof figures for the PDF's technical table: panels that fit / do not fit the stated roof (None when no roof was stated)."""
    if not rf:
        return None
    return {"panels": rf["panels"], "panel_w": f"{rf['panel_w']:.0f}", "fit": rf["fit"], "extra": rf["extra"],
            "fit_kwp": f"{rf['fit_kwp']:.1f}", "extra_kwp": f"{rf['extra_kwp']:.1f}",
            "roof_area_m2": f"{rf['roof_area_m2']:.0f}", "extra_area_m2": f"{rf['extra_area_m2']:.0f}"}


def _date_for_language(date_str: str, language: str) -> str:
    """The quote's dd/mm/yyyy date, shown month-first (mm/dd/yyyy) on an English quote and day-first on a Spanish one."""
    if language == "es":
        return date_str
    parts = str(date_str).split("/")
    if len(parts) == 3 and all(p.isdigit() for p in parts):
        return f"{parts[1]}/{parts[0]}/{parts[2]}"
    return date_str


def _utility_name(utility: dict) -> str | None:
    """The client's distributor abbreviation (CNFL, ICE, …) for the bill footnote; None when unknown or unreadable."""
    utility = utility or {}
    if utility.get("distributor_abbrev"):              # Off-Grid/Hybrid store the tariff with its abbreviation (consumption.utility)
        return utility["distributor_abbrev"]
    dist_id = utility.get("distributor_id")
    if not dist_id:
        return None
    try:
        from database.tariffs_db import list_distributors

        d = next((d for d in list_distributors() if d.get("id") == dist_id), None)
        return (d.get("abbreviation") or d.get("name")) if d else None
    except Exception:                                   # noqa: BLE001 — a footnote word never blocks the PDF
        return None


def _build_context(data: dict, language: str) -> dict:
    """Flatten and format wizard data dict into Jinja2 template context."""
    from wizard.state import get_asset_b64

    es = (language == "es")
    b = data["billing_avg"]
    ben = data["benefits"]
    tech = data["technical"]
    co = data["company"]

    cost_items_fmt = []
    for ci in data["cost_items"]:
        cost_items_fmt.append({
            "item":  ci["item"]    if es else ci.get("item_en", ci["item"]),
            "qty":   _qty(ci.get("qty")),
            "specs": ci["specs"]   if es else ci.get("specs_en", ci["specs"]),
            "total": _usd(ci["total"]),
        })

    return {
        "logo_b64":            get_asset_b64("logo"),
        "signature_b64":       get_asset_b64("signature"),
        "signature_white_b64": get_asset_b64("signature_white"),
        "isotipo_white_b64":   get_asset_b64("isotipo_white"),
        "date":           _date_for_language(data["date"], language),
        "quote_number":   data.get("quote_number", ""),
        "client":         data["client"],
        "system_type_label": data["system_type_label"],
        "intro_lines":    data["intro_lines"],
        "billing_avg": {
            "consumption_kwh":     _kwh(b["consumption_kwh"]),
            "bill_crc":            _crc(b["bill_crc"]),
            "generation_kwh":      _kwh(b["generation_kwh"]),
            "new_consumption_kwh": _kwh(b["new_consumption_kwh"]),
            "new_bill_crc":        _crc(b["new_bill_crc"]),
            "savings_crc":         _crc(b["savings_crc"]),
        },
        "benefits": {
            "savings_year1":        _usd(ben["savings_year1_usd"]),
            "savings_25yr":         _usd(ben["savings_25yr_usd"]),
            "irr":                  _pct(ben["irr_pct"]),
            "roi":                  f"{ben['roi_years']:.2f}",
            "avg_monthly_savings":  _usd(ben["avg_monthly_savings_usd"]),
            "pct_savings":          _pct(ben["pct_savings"]),
            "notes":                data.get("benefits_notes_es" if es else "benefits_notes_en", ""),
        },
        "cost_items":    cost_items_fmt,
        "subtotal_usd":  _usd(data.get("subtotal_usd", data["total_usd"])),
        "iva_usd":       _usd(data.get("iva_usd", 0)),
        "total_usd":     _usd(data["total_usd"]),
        "technical": {
            "system_kw":      f"{tech['system_kw']:.2f}",
            "area_m2":        str(tech["area_m2"]),
            "panel_count":    str(tech["panel_count"]),
            "inverter_count": str(tech["inverter_count"]),
            # AI-estimated (daytime consumption fraction), not simulated like
            # Off-Grid's — see wizard/grid_zero.py: _scenario_projection().
            # None when never calculated (draft never ran "Calcular MPPT").
            "self_consumption_pct": _pct(tech["self_consumption_pct"], 0) if tech.get("self_consumption_pct") is not None else "—",
        },
        "cost_per_wp":            f"{data['cost_per_wp']:.2f}",
        "warranty_inverter_years": data.get("warranty_inverter_years" if es else "warranty_inverter_years_en", "5 años"),
        "payment_notes":  data.get("payment_notes_es" if es else "payment_notes_en", []),
        "bank_local_lines":  data.get("bank_local_lines"    if es else "bank_local_lines_en",  []),
        "bank_intl_lines":   data.get("bank_intl_lines"     if es else "bank_intl_lines_en",   []),
        "company": {
            "contact_name":  co.get("contact_name", ""),
            "contact_title": co.get("contact_title", "") if es else co.get("contact_title_en", co.get("contact_title", "")),
            "license":       co.get("license", ""),
            "phone":         co.get("phone", ""),
            "email":         co.get("email", ""),
            "website":       co.get("website", ""),
        },
        "validity_days": data.get("validity_days", 15),
    }


def _build_context_off_grid(data: dict, language: str) -> dict:
    """
    Flatten and format Off-Grid/Hybrid wizard data into Jinja2 template context.

    No billing_avg/benefits (no utility bill or grid-savings model for a
    system with no — or, for Hybrid, only partial — grid dependency) —
    replaced by battery/discharge/autonomy technical fields instead.
    """
    from wizard.state import get_asset_b64

    es = (language == "es")
    tech = data["technical"]
    co = data["company"]
    hybrid_savings = data.get("hybrid_savings")

    cost_items_fmt = []
    for ci in data["cost_items"]:
        cost_items_fmt.append({
            "item":  ci["item"]    if es else ci.get("item_en", ci["item"]),
            "qty":   _qty(ci.get("qty")),
            "specs": ci["specs"]   if es else ci.get("specs_en", ci["specs"]),
            "total": _usd(ci["total"]),
        })

    return {
        "logo_b64":            get_asset_b64("logo"),
        "signature_b64":       get_asset_b64("signature"),
        "signature_white_b64": get_asset_b64("signature_white"),
        "isotipo_white_b64":   get_asset_b64("isotipo_white"),
        "date":           _date_for_language(data["date"], language),
        "quote_number":   data.get("quote_number", ""),
        "client":         data["client"],
        "system_type_label": data["system_type_label"],
        "intro_lines":    data["intro_lines"],
        "cost_items":    cost_items_fmt,
        "subtotal_usd":  _usd(data.get("subtotal_usd", data["total_usd"])),
        "iva_usd":       _usd(data.get("iva_usd", 0)),
        "total_usd":     _usd(data["total_usd"]),
        "technical": {
            "system_kw":              f"{tech['system_kw']:.2f}",
            "area_m2":                 str(tech["area_m2"]),
            "daily_generation_kwh":    _kwh(tech.get("daily_generation_kwh", 0)),
            "battery_kwh":             _kwh(tech.get("battery_kwh", 0)),
            "discharge_pct":           _pct(tech.get("discharge_pct", 0)),
            # None when the draft has no real daily PVGIS series to simulate
            # against (see wizard/off_grid.py: _og_monthly_coverage_and_sim()).
            "utilization_pct":        _pct(tech["utilization_pct"], 0) if tech.get("utilization_pct") is not None else "—",
            "roof_fit":               _roof_fit_fmt(tech.get("roof_fit")),
            "usable_kwh":             _kwh(tech["usable_kwh"], 1) if tech.get("usable_kwh") else None,
            "autonomy_days":          f"{tech['autonomy_days']:.1f}" if tech.get("autonomy_days") else None,
            "worst_month_cov":        f"{tech['worst_month_cov']:.1f}×" if tech.get("worst_month_cov") else None,
            "typical_min_soc":        f"{tech['typical_min_soc']:.0f}%" if tech.get("typical_min_soc") is not None else None,
        },
        # Hybrid only — Off-Grid has no grid bill to compare against, so this
        # stays None there (guarded in the template with {% if hybrid_savings %}).
        "hybrid_savings": {
            "old_bill_crc":  _crc(hybrid_savings["old_bill_crc"]),
            "new_bill_crc":  _crc(hybrid_savings["new_bill_crc"]),
            "savings_crc":   _crc(hybrid_savings["savings_crc"]),
            "savings_pct":   _pct(hybrid_savings["savings_pct"], 0),
        } if hybrid_savings else None,
        "cost_per_wp":            f"{data['cost_per_wp']:.2f}",
        "warranty_inverter_years": data.get("warranty_inverter_years" if es else "warranty_inverter_years_en", "5 años"),
        "warranty_battery_years":  data.get("warranty_battery_years" if es else "warranty_battery_years_en", "10 años"),
        "payment_notes":  data.get("payment_notes_es" if es else "payment_notes_en", []),
        "scope":          data.get("scope_es" if es else "scope_en"),
        "bank_local_lines":  data.get("bank_local_lines"    if es else "bank_local_lines_en",  []),
        "bank_intl_lines":   data.get("bank_intl_lines"     if es else "bank_intl_lines_en",   []),
        "company": {
            "contact_name":  co.get("contact_name", ""),
            "contact_title": co.get("contact_title", "") if es else co.get("contact_title_en", co.get("contact_title", "")),
            "license":       co.get("license", ""),
            "phone":         co.get("phone", ""),
            "email":         co.get("email", ""),
            "website":       co.get("website", ""),
        },
        "validity_days": data.get("validity_days", 15),
    }


# ── wizard blob → data dict ──────────────────────────────────────────────────

def build_from_wizard_blob(
    blob: dict,
    proposal: dict,
    quote_str: str,
    version_date: str | None = None,
) -> dict:
    """Convert a saved version JSONB blob into the data dict expected by generate_pdf()."""
    from wizard.state import get_company_info, get_bank_info
    from datetime import date as _dt

    meta        = blob.get("meta", {})
    client_data = blob.get("client", {})
    site        = blob.get("site", {})
    utility     = blob.get("utility", {})
    consumption = blob.get("consumption", {})
    equipment   = blob.get("equipment", {})
    costs       = blob.get("costs", {})

    language    = meta.get("language", "es")
    panel       = equipment.get("panel", {})
    inverter    = equipment.get("inverter", {})
    system_type = proposal.get("system_type", "grid_zero")
    is_off_grid = system_type != "grid_zero"

    # The two wizards store their sizing result under different keys: Grid Zero
    # writes equipment.chosen_scenario, Off-Grid/Hybrid write equipment.array
    # (plus equipment.battery_bank). This function only ever read
    # chosen_scenario, so every Off-Grid PDF generated from the Cotizaciones
    # list came out with 0.00 kW / 0.0 m² / 0.00 kWh in DETALLES TÉCNICOS and
    # $0.00/Wp. The wizard's own Step 8 was unaffected — it builds its data
    # dict directly instead of going through here.
    chosen       = equipment.get("chosen_scenario", {}) or {}
    array        = equipment.get("array", {}) or {}
    battery_bank = equipment.get("battery_bank", {}) or {}

    if is_off_grid:
        panel_count = int(array.get("panel_count") or equipment.get("panel_count") or 0)
        system_kw   = float(array.get("array_kw") or 0)
    else:
        panel_count = int(chosen.get("total_panels") or 0)
        system_kw   = float(chosen.get("system_kw") or 0)

    # ── Cost items ────────────────────────────────────────────────────────────
    inv_qty    = 1
    cost_items = []
    for li in costs.get("line_items", []):
        qty     = li.get("qty")
        iva_pct = float(li.get("iva_pct") or 0)
        # The wizard already stores a computed `total` per line; prefer it.
        # Recomputing here read "unit_cost_usd", a key the wizard has never
        # written (it writes "unit_cost"), so every line total silently came
        # out $0.00 while the Total row — which comes from costs.total_usd,
        # not from summing these — stayed correct. That only affected PDFs
        # generated from the Cotizaciones list, since the wizard's own Step 8
        # builds its data dict directly rather than going through here.
        if li.get("total") is not None:
            total = round(float(li["total"]), 2)
        else:
            unit  = float(li.get("unit_cost") or li.get("unit_cost_usd") or 0)
            total = round((float(qty) if qty is not None else 1) * unit * (1 + iva_pct), 2)
        if li.get("item") == "Inversores" and qty:
            inv_qty = int(float(qty))
        cost_items.append({
            "item":     li.get("item", ""),
            "item_en":  li.get("item_en") or li.get("item", ""),
            "qty":      qty,
            "specs":    li.get("specs", ""),
            "specs_en": li.get("specs_en") or li.get("specs", ""),
            "total":    total,
        })

    total_usd    = float(costs.get("total_usd") or 0)
    subtotal_usd = float(costs.get("subtotal_usd") or total_usd)
    iva_usd      = float(costs.get("iva_usd") or 0)
    cost_per_wp = round(total_usd / (system_kw * 1000), 2) if system_kw else 0.0
    # Off-Grid's sizing step already stored the array area; only fall back to
    # deriving it from panel dimensions when it isn't there (Grid Zero).
    area_m2 = float(array.get("area_m2") or 0) or round(
        panel_count * float(panel.get("width_m") or 1.134) * float(panel.get("height_m") or 2.278), 1
    )
    if is_off_grid and equipment.get("inverter_qty"):
        inv_qty = int(float(equipment["inverter_qty"]))

    # ── Billing / financials (best-effort recompute) ──────────────────────────
    billing_avg = {
        "consumption_kwh": 0.0, "bill_crc": 0.0,
        "generation_kwh": 0.0, "new_consumption_kwh": 0.0,
        "new_bill_crc": 0.0, "savings_crc": 0.0,
    }
    benefits = {
        "savings_year1_usd": 0.0, "savings_25yr_usd": 0.0,
        "irr_pct": 0.0, "roi_years": 0.0,
        "avg_monthly_savings_usd": 0.0, "pct_savings": 0.0,
    }
    # Grid Zero's monthly-coverage chart data — real 12-month billed
    # consumption vs. PVGIS-driven per-month generation for the sized array.
    monthly_coverage: dict = {}
    # Off-Grid/Hybrid field-diff fix (PLAN §1.8's Off-Grid Step 8 task): the
    # wizard's own inline Off-Grid Step 8 dict (wizard/off_grid.py:
    # step8_review()) has always carried `monthly_coverage` AND a
    # sim-preferred `technical.utilization_pct`, both from
    # `_og_monthly_coverage_and_sim()` (now `calculations/og_coverage.py:
    # og_monthly_coverage_and_sim()` — a pure move, same implementation);
    # build_from_wizard_blob() never called it, so any Off-Grid/Hybrid PDF
    # generated from the Cotizaciones list rendered no "Cobertura mensual"
    # chart at all, and fell back to the (numerically-equal in practice, but
    # not the do-not-drop-item-3-mandated code path) reliability-scenario
    # bank's own `utilization_pct`. Closed here, additively, off the exact
    # same shared helper Off-Grid's Step 6/Step 8 wizard screens use, so both
    # callers inherit the fix and there is still exactly one implementation.
    og_sim: dict | None = None
    if is_off_grid:
        try:
            from calculations.og_coverage import og_monthly_coverage_and_sim

            battery = equipment.get("battery", {}) or {}
            monthly_coverage, og_sim = og_monthly_coverage_and_sim(
                array, battery, battery_bank, consumption, site,
            )
        except Exception:
            pass
    try:
        from calculations.sizing_grid_zero import size_system, compute_avg_billing
        from calculations.financials import calculate_irr, calculate_roi, calculate_25yr_savings
        from database.tariffs_db import get_tariff_tiers, list_tariff_types
        from utils.currency import get_exchange_rate

        xr             = get_exchange_rate()
        avg_kwh        = float(consumption.get("avg_kwh") or 0)
        pvgis_monthly  = (site.get("pvgis_data") or {}).get("monthly_kwh_kwp", [])
        monthly_kwh    = [m["kwh"] for m in consumption.get("months_data", [])] or [avg_kwh] * 12
        tariff_type_id = utility.get("tariff_type_id")

        if pvgis_monthly and tariff_type_id and avg_kwh and panel_count:
            tiers       = get_tariff_tiers(tariff_type_id)
            tt_list     = list_tariff_types(utility.get("distributor_id", ""))
            tariff_type = next((t for t in tt_list if t["id"] == tariff_type_id), {})

            sizing = size_system(avg_kwh, pvgis_monthly, float(panel.get("wp") or 620), panel_count)
            bill_gen = sizing["monthly_generation"]
            if not is_off_grid:
                # Zero export: only the solar that is used at the moment it is made lowers the bill. The hourly replay with the zone's real
                # 5-year sun says how much of the consumption that is; the month-by-month shape follows the PVGIS generation, never above that
                # month's consumption. No history for the zone -> the old figure (all generation counts).
                try:
                    from webapp.wizard_steps import sim_check

                    real = sim_check.grid_zero_real(blob, system_kw, float(inverter.get("kw") or 0) * inv_qty)
                    avg_gen = sum(bill_gen) / len(bill_gen) if bill_gen else 0.0
                    if real and avg_gen > 0:
                        used_avg = min(avg_gen, real["mean_pct"] / 100.0 * avg_kwh)
                        bill_gen = [min(g * used_avg / avg_gen, kwh) for g, kwh in zip(bill_gen, monthly_kwh)]
                except Exception:
                    pass
            avg_b  = compute_avg_billing(monthly_kwh, bill_gen, tariff_type, tiers, xr)

            sc = float(avg_b.get("savings_crc") or 0)
            billing_avg = {
                "consumption_kwh":     float(avg_b["consumption_kwh"]),
                "bill_crc":            float(avg_b["bill_crc"]),
                "generation_kwh":      float(sizing["avg_generation_kwh"]),
                "new_consumption_kwh": float(avg_b["new_consumption_kwh"]),
                "new_bill_crc":        float(avg_b["new_bill_crc"]),
                "savings_crc":         sc,
            }

            yr1_usd = round(sc * 12 / xr, 2) if xr else 0.0
            tc      = total_usd * xr
            benefits = {
                "savings_year1_usd":     yr1_usd,
                "savings_25yr_usd":      round(calculate_25yr_savings(sc * 12) / xr, 2) if xr else 0.0,
                "irr_pct":               calculate_irr(tc, sc * 12) if sc and tc else 0.0,
                "roi_years":             calculate_roi(tc, sc * 12) if sc and tc else 0.0,
                "avg_monthly_savings_usd": round(yr1_usd / 12, 2),
                "pct_savings":           float(avg_b.get("pct_savings") or 0),
            }

            # Field-diff fix (PLAN §1.8's Step 6 task): the wizard's own inline
            # Step 8 dict has always carried this (wizard/grid_zero.py
            # "monthly_coverage": built from sizing["monthly_generation"]);
            # build_from_wizard_blob() never did, so every Grid Zero PDF
            # generated from the Cotizaciones list rendered no coverage chart
            # at all. Fixed here, additively, so both callers inherit it.
            if not is_off_grid:
                gen_12 = sizing.get("monthly_generation") or []
                if len(gen_12) == 12 and len(monthly_kwh) == 12:
                    monthly_coverage = {
                        "generation": [round(v, 1) for v in gen_12],
                        "consumption": [round(v, 1) for v in monthly_kwh],
                    }
    except Exception:
        pass

    _scope_es, _scope_en = _scope_block(consumption, system_type, language)
    company = get_company_info()
    bank    = get_bank_info()
    inv_warranty = inverter.get("warranty_yr", 5)
    # Off-Grid/Hybrid only — absent (and unused) on a Grid Zero blob, which
    # has no `equipment.battery`. Another field-diff fix (PLAN §1.8): the
    # wizard's own inline Off-Grid/Hybrid Step 8 dict has always carried
    # this (wizard/off_grid.py: battery_warranty = equipment["battery"].
    # get("warranty_yr", 10)); build_from_wizard_blob() never did, so any
    # Off-Grid/Hybrid PDF generated from the Cotizaciones list always showed
    # the template's hardcoded "10 años" default regardless of the actual
    # battery's warranty.
    battery_warranty = (equipment.get("battery") or {}).get("warranty_yr", 10)
    sys_labels   = {"grid_zero": "Grid Zero", "off_grid": "Off-Grid", "hybrid": "Híbrido"}

    # Hybrid's AC-coupling disclosure (PLAN §1.10 item 19), verbatim from
    # wizard/hybrid.py:step8_review(), which appends this to
    # session_state["wizard_proposal_text"] on every Step 8 render (even an
    # empty intro) before Streamlit's list page generates a PDF from it.
    # webapp/blueprints/wizard.py's paso8_intro_generar only appends it when
    # "Generar con IA" is clicked -- this mirrors it here too so a Hybrid PDF
    # carries the note even from a manually-typed or never-regenerated intro,
    # matching Streamlit's "every render" behavior for the artifact that
    # actually matters. Same idempotency rule: never duplicate.
    _proposal_text = blob.get("proposal_text", "") or ""
    if system_type == "hybrid":
        from wizard.hybrid import _AC_COUPLING_NOTE_ES, _AC_COUPLING_NOTE_EN
        _note = _AC_COUPLING_NOTE_ES if language == "es" else _AC_COUPLING_NOTE_EN
        if _note not in _proposal_text:
            _proposal_text = (_proposal_text + "\n\n" + _note).strip()

    return {
        "date":              version_date or _dt.today().strftime("%d/%m/%Y"),
        "quote_number":      quote_str,
        "monthly_coverage":  monthly_coverage,
        "client": {
            "name":     client_data.get("name") or proposal.get("client_name", ""),
            # site never carries an "address" key — wizard/common.py's site step
            # writes city/province — so this used to fall through to "" and the
            # UBICACIÓN row rendered blank on any proposal whose client record
            # had no address of its own. `or` (not .get(default)) throughout:
            # these keys routinely exist holding an empty string.
            "location": (client_data.get("address")
                         or site.get("address")
                         or _site_location(site)),
            "nise":     client_data.get("nise") or "N/A",
            # Proyecto / espacio (migration 075): the proposals row is the source of truth, the blob a fallback.
            "project":  proposal.get("project_label") or client_data.get("project_label") or "",
        },
        "system_type_label": sys_labels.get(proposal.get("system_type", "grid_zero"), "Grid Zero"),
        "intro_lines":       [_proposal_text] if _proposal_text else [],
        "billing_avg":       billing_avg,
        "benefits":          benefits,
        "benefits_notes_es": "No se considera la entrega de excedentes de energía a la red eléctrica.",
        "benefits_notes_en": "Excess energy delivered to the grid is not considered",
        "cost_items":        cost_items,
        "subtotal_usd":      subtotal_usd,
        "iva_usd":           iva_usd,
        "total_usd":         total_usd,
        "technical": {
            "system_kw":      system_kw,
            "area_m2":        area_m2,
            "panel_count":    panel_count,
            "inverter_count": inv_qty,
            # Off-Grid/Hybrid columns — read by _build_context_off_grid(), which
            # renders a different set of metrics than Grid Zero. Absent (and
            # unused) on a Grid Zero blob, where battery_bank/array are empty.
            "daily_generation_kwh": float(array.get("daily_generation_kwh") or 0),
            "battery_kwh":          float(battery_bank.get("total_kwh_installed") or 0),
            "discharge_pct":        float(battery_bank.get("discharge_pct") or 0),
            # Prefer the fresh og_monthly_coverage_and_sim() simulation
            # (do-not-drop item 3); fall back to the persisted reliability-
            # scenario bank's own utilization_pct — numerically the same real
            # simulation in practice, just the value already on the blob —
            # for a draft with no cached daily PVGIS series to re-simulate
            # against. None (not 0) only when neither is available, so the
            # template renders "—" rather than claiming a real 0% utilization.
            "utilization_pct":      (og_sim["utilization_pct"] if og_sim else battery_bank.get("utilization_pct")),
            # Grid Zero's solar-utilization figure, stored by the Step 6
            # projection. None (not 0) when a draft never ran "Calcular MPPT",
            # so the template renders "—" instead of a fake 0%.
            "self_consumption_pct": (equipment.get("projection") or {}).get("self_consumption_pct"),
            # Off-Grid/Hybrid only: installed panels vs. the roof area stated in Objetivos (None when none was stated).
            "roof_fit": _roof_fit(blob, is_off_grid, panel_count, panel),
            **_autonomy_figures(blob, is_off_grid, system_type, equipment.get("battery") or {}, battery_bank, consumption, monthly_coverage, system_kw),
        },
        # Hybrid only — set by wizard/off_grid.py Step 6 when grid-connected
        # with a known tariff; None (and unused) for Off-Grid/Grid Zero.
        "hybrid_savings": equipment.get("hybrid_savings"),
        # Distributor named in the bill footnote (was hard-coded "CNFL": Juan Diego Castro is ICE, 2026-12-15).
        "utility_name": _utility_name(consumption.get("utility") or utility),
        "cost_per_wp":               cost_per_wp,
        "warranty_inverter_years":   f"{inv_warranty} años",
        "warranty_inverter_years_en": f"{inv_warranty} years",
        "warranty_battery_years":    f"{battery_warranty} años",
        "warranty_battery_years_en": f"{battery_warranty} years",
        "payment_notes_es": [
            "Solicitamos un pago inicial del 70% por adelantado y el 30% restante contra entrega del proyecto",
            "Duración estimada: 21 días después del pago inicial",
            "Se entrega factura electrónica por el monto total",
            "Los pagos se realizan mediante transferencia bancaria a la siguiente cuenta:",
        ],
        "payment_notes_en": [
            "We request an initial payment of 70% in advance and the remaining 30% upon project delivery",
            "Estimated duration: 21 days after initial payment",
            "An electronic invoice is provided for the full amount",
            "Payments are made via bank transfer to the following account:",
        ],
        "scope_es": _scope_es,
        "scope_en": _scope_en,
        "bank_local_lines":    bank["bank_local_lines"],
        "bank_intl_lines":     bank["bank_intl_lines"],
        "bank_local_lines_en": bank["bank_local_lines_en"],
        "bank_intl_lines_en":  bank["bank_intl_lines_en"],
        "company":       company,
        "validity_days": 15,
    }


# ── public API ───────────────────────────────────────────────────────────────

def generate_pdf(data: dict, system_type: str, language: str) -> bytes:
    """
    Render proposal to PDF bytes.

    Args:
        data: Wizard data dict (see MARIA_JOSE_DATA for shape).
        system_type: 'grid_zero' | 'off_grid' | 'hybrid'
        language: 'es' | 'en'

    Returns PDF bytes ready for download or Supabase Storage upload.
    """
    env = Environment(
        loader=FileSystemLoader(str(TEMPLATE_DIR)),
        autoescape=True,
    )
    # Hybrid shares the off_grid template file — same technical shape
    # (array + battery + discharge), just a different system_type_label.
    template_key = "grid_zero" if system_type == "grid_zero" else "off_grid"
    template = env.get_template(f"{template_key}_{language}.html")
    context = _build_context(data, language) if system_type == "grid_zero" else _build_context_off_grid(data, language)

    # Monthly-coverage chart. Built here rather than in each wizard so both
    # system types and both languages share one implementation, and so a
    # proposal without usable 12-month data simply renders no chart section
    # (monthly_coverage_svg returns "") instead of raising.
    from proposals.charts import monthly_coverage_svg

    _coverage = data.get("monthly_coverage") or {}
    context["coverage_chart_svg"] = monthly_coverage_svg(
        _coverage.get("generation"),
        _coverage.get("consumption"),
        language,
        # Grid Zero intentionally generates less than total consumption (it
        # covers daytime use only, the grid covers the rest), so months below
        # the line are normal there and must not be flagged. Off-Grid/Hybrid
        # have no grid to fall back on, so a shortfall is a real finding.
        flag_shortfall=(system_type != "grid_zero"),
        # Grid Zero has no battery — recharge_kwh stays None there and the
        # chart falls back to its original plain consumption bar.
        recharge_kwh=_coverage.get("recharge"),
        direct_kwh=_coverage.get("direct"),
    )

    context["utility_name"] = data.get("utility_name")

    def _render(ctx: dict):
        return weasyprint.HTML(string=template.render(**ctx), base_url=str(TEMPLATE_DIR)).render()

    doc = _render(context)
    if len(doc.pages) > 1:
        # One page is the design. When the content spills over, retry tighter before accepting a 2nd page: first only
        # tighter cell padding and gaps, then also the loads box cut to its top rows. The first variant that fits one page
        # wins; when none does, the full-size layout is kept (its tables move whole to page 2, never split).
        # Juan Diego Castro 2026-12-15: 12 cost lines + 9 backed-up loads overflowed by the warranty table.
        scope = context.get("scope")
        variants = [{"compact": True}]
        if scope and len(scope.get("rows") or []) > len(scope.get("rows_compact") or []):
            variants.append({"compact": True, "scope": {**scope, "rows": scope["rows_compact"], "more": scope["more_compact"]}})
        for extra in variants:
            trial = _render({**context, **extra})
            if len(trial.pages) == 1:
                doc = trial
                break
    return doc.write_pdf()


def upload_pdf(pdf_bytes: bytes, proposal_id: str, version_number: int, client_name: str) -> str:
    """
    Upload PDF to Supabase Storage.
    Path: proposals/{proposal_id}/v{n}_{date}_{client}.pdf
    Returns the storage path string.
    """
    from database.supabase_client import get_client
    import unicodedata
    today = dt.today().strftime("%Y-%m-%d")
    # Storage keys must be ASCII-safe. Strip diacritics (á/é/í/ó/ú/ñ -> a/e/i/o/u/n
    # via Unicode decomposition) before replacing spaces, or any client name with
    # an accent -- most Costa Rican names, including "María José" -- produces an
    # invalid key and the upload fails with a 400.
    ascii_name = unicodedata.normalize("NFKD", client_name).encode("ascii", "ignore").decode("ascii")
    safe_name = ascii_name.replace(" ", "_")
    path = f"proposals/{proposal_id}/v{version_number}_{today}_{safe_name}.pdf"

    client = get_client()
    client.storage.from_("solar-tool").upload(
        path=path,
        file=pdf_bytes,
        # upsert: true -- without it, regenerating a PDF for the same version
        # on the same day (an entirely normal "tweak and re-download" flow)
        # hits the same storage key twice and Supabase returns a 409 Duplicate.
        file_options={"content-type": "application/pdf", "upsert": "true"},
    )
    return path
