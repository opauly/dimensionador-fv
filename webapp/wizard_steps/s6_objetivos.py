"""Step 6 — Objetivos. Phase 24 Step 3 (PLAN_PHASE24_OBJETIVOS.md §1.1, §1.2, §1.8).

The user states the design goals once; the step shows an equipment-free "sweet spot" for them (Piso / Punto óptimo /
Techo) and is MANDATORY: nothing from Equipos onward opens until the goals are confirmed (`is_ready()`, enforced by
`wizard.py:_guard()` on the server, not just by a disabled button).

`objectives` blob section (a new durable section — see wizard/draft.py):
    {"system_type": "off_grid", "preset": "recomendado" | "minimo" | "maximo" | "personalizado" | "sugerido",
     "goals": {...}, "assumptions": {...Hybrid only...}, "confirmed": bool, "ack_ceiling_pct": float | None,
     "source": "user"}
`goals` holds the calibrated-tier fields for Off-Grid / Hybrid (plus Hybrid's optional `reduction_target_pct`), or
Grid Zero's `reduction_target_pct` / `max_dc_ac_ratio` / `max_system_kwp`. The sweet-spot block is derived on every
render, never stored. Grid Zero's AI daytime fraction is cached in `scratch.obj.daytime`, keyed by a hash of the loads
and city, so it is computed on first view and again only if those change.

Single owner of autonomy (Oscar, 2026-10-06): Off-Grid Step 4 no longer asks for it. Step 6 Equipos (unchanged) still
reads `consumption.autonomy_days`, so confirming Objetivos mirrors the goal there — Off-Grid's `autonomy_days`,
Hybrid's `backup_nights` (its closest equivalent; Hybrid has no autonomy goal of its own).
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import fields as dc_fields
from dataclasses import replace

from calculations import design_targets as dt
from calculations.sizing_off_grid import HybridDesignTier, OffGridDesignTier
from wizard import draft

# Drafts already at or past Equipos (new numbering) when this ships have no objectives; they open with default goals
# and are never blocked (plan §1.8, Q7).
GRANDFATHER_FROM_STEP = 7

PRESET_LABELS = {"minimo": "Mínimo aceptable", "recomendado": "Recomendado", "maximo": "Máxima autonomía + crecimiento"}
_PRESET_INDEX = {"minimo": 0, "recomendado": 1, "maximo": 2}
# "Según datos reales" (Off-Grid only): the values the real-data simulation supports — autonomy 2 days and ~2x PV coverage already meet
# "98% of days with energy, no stretch over 2 days" (more PV barely helps beyond that); margin and inverter ceiling are policy, so
# they take the "Mínimo aceptable" neighbourhood. Everything else (hidden goals) follows the "Recomendado" tier.
DEFAULT_MAX_FAIL_DAYS = 2.0           # off-grid pre-fill (Opciones avanzadas, with fleet data; Oscar 2026-12-09): at most 2 days a year on average over the real years (~5 in the worst year) for the Óptimo and Máximo; 0 = none, not even in the worst year. The Mínimo is sized by the daily recharge
DEFAULT_FUTURE_GROWTH_PCT = 30.0      # off-grid Máximo column: sized for this much more daily consumption (Oscar, 2026-12-08)
DEFAULT_OUTAGE_COVER_PCT = 90.0       # hybrid: share of real grid outages the battery must outlast (the fleet simulation's own bar), pre-filled
DEFAULT_NIGHT_COVER_PCT = None        # hybrid: nights are an energy-savings matter, not reliability: not asked by default
DEFAULT_ROOF_PANEL_W = 620.0      # pre-filled value of the editable "Potencia del panel de referencia" field (the user owns the number)
DATA_PRESET = "datos_reales"
_DATA_PRESET_LABEL = "Según datos reales"
_DATA_PRESET_GOALS = {"off_grid": {"reserve_soc_pct": 25.0, "autonomy_days": 2.0, "pv_design_factor": 2.0, "inverter_loading_target_pct": 80.0}}


def _preset_keys(system_type: str) -> list[str]:
    """Preset buttons for a system type, in display order."""
    return ([DATA_PRESET] if system_type in _DATA_PRESET_GOALS else []) + list(PRESET_LABELS)


def _preset_label(key: str) -> str:
    return _DATA_PRESET_LABEL if key == DATA_PRESET else PRESET_LABELS[key]


# "Usar datos reales de la flota" (Oscar, 2026-12-07): one checkbox replaces the preset buttons. The three columns are always Mínimo /
# Recomendado / Máxima autonomía; the box says where they come from. Its state lives in the reliability goal itself: on = the goal is set
# (the columns come from the fleet simulation), off = it is empty (the columns come from the formulas of the theoretical tiers).
_FLEET_GOAL = {"off_grid": ("max_fail_days_year", DEFAULT_MAX_FAIL_DAYS), "hybrid": ("outage_cover_pct", DEFAULT_OUTAGE_COVER_PCT)}


def worst_year_goal(goals: dict) -> float:
    """The worst-year limit that goes with the off-grid "días al año sin cubrir" goal: a goal of 0 means none, not even in the worst
    year; any other goal leaves the worst year free (one parameter only, Oscar 2026-12-09)."""
    g = goals.get("max_fail_days_year")
    return 0.0 if g is not None and float(g) <= 0 else float("inf")


def _uses_fleet(system_type: str, goals: dict) -> bool:
    return system_type in _FLEET_GOAL and goals.get(_FLEET_GOAL[system_type][0]) is not None


def _fleet_toggle_goals(system_type: str, on: bool) -> dict:
    """The goals the checkbox sets: the mode's starting values plus the reliability goal on or off."""
    name, default = _FLEET_GOAL[system_type]
    preset = DATA_PRESET if on and system_type in _DATA_PRESET_GOALS else "recomendado"
    return {**_preset_goals(system_type, preset), name: default if on else None}

_EXPANSION_OPTIONS = [("none", "Ninguna"), ("one", "Una"), ("two", "Dos")]

# name, label, unit, kind, step, help — in display order.
_N = "number"
_S = "select"
FIELD_SPECS: dict[str, list[dict]] = {
    "off_grid": [
        {"name": "autonomy_days", "label": "Días de autonomía", "unit": "días", "kind": _N, "step": 0.25,
         "help": "Días de consumo que el banco de baterías debe cubrir sin generación solar."},
        {"name": "max_fail_days_year", "label": "Días al año sin cubrir (Óptimo y Máximo)", "unit": "días/año", "kind": _N, "step": 0.5, "optional": True,
         "help": "Cuántos días al año, como máximo, puede quedar el sistema sin cubrir todo el consumo (la batería llega a su mínimo, casi siempre de madrugada tras varios días nublados), en promedio de {años} de clima real de la zona del sitio. Es la meta del Punto óptimo y del Máximo: más alto = sistema más chico. 2 ≈ unos 5 días en el peor año; 0 = ninguno, ni en el peor año (el doble de sistema, para clientes sin planta). El Mínimo solo pide abastecer la carga y recargar la batería al 100 % en un día normal; la autonomía, el margen y la cobertura FV de abajo no se usan. Rango 0–15."},
        {"name": "future_growth_pct", "label": "Crecimiento futuro (escenario Máximo)", "unit": "% más consumo", "kind": _N, "step": 5, "optional": True,
         "help": "El escenario Máximo se dimensiona para este consumo extra, por si el cliente quiere quedar holgado. Mínimo y Óptimo usan el consumo de hoy. Solo con «Usar datos reales de la flota». Rango 0–200 %."},
        {"name": "typical_min_soc_pct", "label": "Nivel mínimo típico de la batería (opcional)", "unit": "%", "kind": _N, "step": 5, "optional": True,
         "help": "Hasta dónde baja la batería en un día normal (antes del amanecer). Si lo pones, la batería se agranda lo necesario para no bajar de ahí, medido con el clima y los consumos reales de la flota. Vacío = no se pide. Rango 30–95 %."},
        {"name": "reserve_soc_pct", "label": "Margen ante falla de FV", "unit": "%", "kind": _N, "step": 5,
         "help": "Batería extra que no cuentas en la autonomía, por si falla la generación. Más margen = batería más grande (35 % pide ≈40 % más batería que 10 %). Sugerido: 20–35 %."},
        {"name": "pv_design_factor", "label": "Cobertura FV", "unit": "× consumo diario", "kind": _N, "step": 0.05,
         "help": "Cuántas veces el consumo diario debe producir el arreglo. Más cobertura = más paneles."},
        {"name": "solar_resource_basis", "label": "Base del recurso solar", "unit": "", "kind": _S,
         "options": [("average_month", "Mes promedio"), ("worst_month", "Peor mes")],
         "help": "Contra qué mes se verifica que el arreglo cumpla su objetivo (no cambia el tamaño recomendado)."},
        {"name": "inverter_loading_target_pct", "label": "Límite de carga del inversor", "unit": "% del pico", "kind": _N, "step": 1,
         "help": "El inversor se calcula como pico ÷ este %. Más bajo = inversor más grande y más margen para arranques de motores."},
        {"name": "growth_energy_pct", "label": "Crecimiento de energía", "unit": "%", "kind": _N, "step": 1,
         "help": "Solo informativo: se reporta, no cambia el tamaño del equipo."},
        {"name": "growth_peak_pct", "label": "Crecimiento de potencia pico", "unit": "%", "kind": _N, "step": 1,
         "help": "Solo informativo: se reporta, no cambia el tamaño del equipo."},
        {"name": "expansion_provision", "label": "Provisión de expansión", "unit": "strings libres", "kind": _S,
         "options": _EXPANSION_OPTIONS, "help": "Entradas de controlador / strings reservados para ampliar el arreglo."},
        {"name": "roof_area_m2", "label": "Área de techo disponible (opcional)", "unit": "m²", "kind": _N, "step": 1, "optional": True,
         "help": "Área del techo donde caben paneles. Con ella se muestra cuántos kWp caben y se compara con el objetivo; déjala vacía si no se conoce."},
        {"name": "roof_panel_w", "label": "Potencia del panel de referencia", "unit": "W", "kind": _N, "step": 10, "optional": True,
         "help": "Potencia de los paneles que piensas usar. Solo sirve para contar cuántos caben en el techo; el panel real se elige en Equipos."},
        {"name": "roof_panel_len_m", "label": "Largo del panel", "unit": "m", "kind": _N, "step": 0.05, "optional": True, "advanced": True,
         "help": "Medida real del panel de referencia (el panel elegido en Equipos usa sus propias medidas)."},
        {"name": "roof_panel_wid_m", "label": "Ancho del panel", "unit": "m", "kind": _N, "step": 0.05, "optional": True, "advanced": True,
         "help": "Medida real del panel de referencia."},
        {"name": "roof_packing_pct", "label": "Techo aprovechable", "unit": "%", "kind": _N, "step": 5, "optional": True, "advanced": True,
         "help": "Parte del área del techo que puede llevar paneles (sin bordes, ventilas, sombras ni pasillos)."},
    ],
    "hybrid": [
        {"name": "reserve_soc_pct", "label": "Reserva de SoC", "unit": "%", "kind": _N, "step": 5,
         "help": "Carga mínima que el inversor reserva para un corte de red (solo se libera si falla la red)."},
        {"name": "backup_nights", "label": "Noches de respaldo", "unit": "noches", "kind": _N, "step": 0.25,
         "help": "Noches de la carga crítica que la batería debe sostener durante un corte."},
        {"name": "cycling_nights", "label": "Noches de ciclado", "unit": "noches", "kind": _N, "step": 0.05,
         "help": "Noches de la carga servida que la ventana diaria de ciclado (sobre la reserva) debe cubrir."},
        {"name": "outage_cover_pct", "label": "Cortes de red que aguanta (Mínimo)", "unit": "% de los cortes", "kind": _N, "step": 1, "optional": True,
         "help": "Qué parte de los apagones reales de la flota (medidos con VRM) debe aguantar la batería sola con las cargas críticas, empezando a cualquier hora de {años} de clima real de la zona. 90 % ≈ apagones de hasta ~6 h; 95 % ≈ ~8 h. El Óptimo y el Máximo piden 5 puntos más. La batería del Mínimo es la más chica que lo cumple; las noches de respaldo y de ciclado de abajo no se usan. Vacío = solo las fórmulas. Rango 50–99 %."},
        {"name": "night_cover_pct", "label": "Noches que debe cubrir (mínimo)", "unit": "% de las noches", "kind": _N, "step": 1, "optional": True,
         "help": "En qué parte de las noches la batería debe llegar al amanecer con la carga crítica, sin comprar a la red ({años} de clima real de la zona). Vacío = no se pide. Rango 50–99 %."},
        {"name": "battery_basis", "label": "Base de la batería", "unit": "", "kind": _S,
         "options": [("critical", "Cargas críticas"), ("critical_plus_comfort", "Críticas + confort"), ("whole_building", "Todo el edificio")],
         "help": "Se registra, pero esta versión del modelo siempre dimensiona con las cargas críticas."},
        {"name": "pv_coverage", "label": "Cobertura FV objetivo", "unit": "× carga servida", "kind": _N, "step": 0.05,
         "help": "Energía diaria del arreglo como múltiplo de la carga que sirve el sistema. Sobre ~1.75× un sitio que no exporta no la aprovecha."},
        {"name": "inverter_islanded_loading_target_pct", "label": "Límite de carga del inversor (isla)", "unit": "% del pico crítico", "kind": _N, "step": 1,
         "help": "Máximo de la potencia del inversor que puede usar el pico de las cargas críticas durante un corte."},
        {"name": "growth_energy_pct", "label": "Crecimiento de energía", "unit": "%", "kind": _N, "step": 1, "help": ""},
        {"name": "growth_peak_pct", "label": "Crecimiento de potencia pico", "unit": "%", "kind": _N, "step": 1, "help": ""},
        {"name": "expansion_provision", "label": "Provisión de expansión", "unit": "strings libres", "kind": _S,
         "options": _EXPANSION_OPTIONS, "help": ""},
        {"name": "roof_area_m2", "label": "Área de techo disponible (opcional)", "unit": "m²", "kind": _N, "step": 1, "optional": True,
         "help": "Área del techo donde caben paneles. Con ella se muestra cuántos kWp caben y se compara con el objetivo; déjala vacía si no se conoce."},
        {"name": "roof_panel_w", "label": "Potencia del panel de referencia", "unit": "W", "kind": _N, "step": 10, "optional": True,
         "help": "Potencia de los paneles que piensas usar. Solo sirve para contar cuántos caben en el techo; el panel real se elige en Equipos."},
        {"name": "roof_panel_len_m", "label": "Largo del panel", "unit": "m", "kind": _N, "step": 0.05, "optional": True, "advanced": True,
         "help": "Medida real del panel de referencia (el panel elegido en Equipos usa sus propias medidas)."},
        {"name": "roof_panel_wid_m", "label": "Ancho del panel", "unit": "m", "kind": _N, "step": 0.05, "optional": True, "advanced": True,
         "help": "Medida real del panel de referencia."},
        {"name": "roof_packing_pct", "label": "Techo aprovechable", "unit": "%", "kind": _N, "step": 5, "optional": True, "advanced": True,
         "help": "Parte del área del techo que puede llevar paneles (sin bordes, ventilas, sombras ni pasillos)."},
        {"name": "reduction_target_pct", "label": "Reducción de kWh objetivo (opcional)", "unit": "% del consumo", "kind": _N, "step": 5, "optional": True,
         "help": "Meta de energía de la red que el sistema debe evitar, sobre el consumo de toda la casa. Déjala vacía si solo importa la cobertura."},

        {"name": "future_growth_pct", "label": "Crecimiento futuro (escenario Máximo)", "unit": "% más consumo", "kind": _N, "step": 5, "optional": True,
         "help": "El escenario Máximo se dimensiona para este consumo extra, por si el cliente quiere quedar holgado. Mínimo y Óptimo usan el consumo de hoy. Rango 0–200 %."},
    ],
    "grid_zero": [
        {"name": "reduction_target_pct", "label": "Reducción de kWh mensual objetivo", "unit": "% del consumo", "kind": _N, "step": 5,
         "help": "Meta principal: porcentaje del consumo mensual (promedio anual) que el sistema debe evitar comprar a la red. Se mide en kWh, no en colones."},
        {"name": "max_dc_ac_ratio", "label": "Relación DC/AC máxima", "unit": "", "kind": _N, "step": 0.05,
         "help": "Cuánto puede superar la potencia del arreglo a la del inversor."},
        {"name": "max_system_kwp", "label": "Tope de tamaño del sistema (opcional)", "unit": "kWp", "kind": _N, "step": 0.5, "optional": True,
         "help": "Límite de kWp por techo, presupuesto u otra razón. Déjalo vacío si no hay."},

        {"name": "future_growth_pct", "label": "Crecimiento futuro (escenario Máximo)", "unit": "% más consumo", "kind": _N, "step": 5, "optional": True,
         "help": "El escenario Máximo se dimensiona para este consumo extra, por si el cliente quiere quedar holgado. Mínimo y Óptimo usan el consumo de hoy. Rango 0–200 %."},
    ],
}

# Off-Grid margin and PV coverage are hard to pick up front; the preset buttons fill them, so they live under "Ajustes finos".
_ADVANCED = {"off_grid": ("autonomy_days", "typical_min_soc_pct", "reserve_soc_pct", "pv_design_factor", "inverter_loading_target_pct"),
             "hybrid": ("reserve_soc_pct", "backup_nights", "cycling_nights", "pv_coverage", "inverter_islanded_loading_target_pct", "future_growth_pct"),
             "grid_zero": ("max_dc_ac_ratio", "future_growth_pct")}
# The fleet reliability goals: set by the "Usar datos reales de la flota" toggle, editable under Opciones avanzadas while it is on.
_FLEET_GOAL_NAMES = {"max_fail_days_year", "outage_cover_pct"}
_ADVANCED = {st: tuple(names) + tuple(n for n in _FLEET_GOAL_NAMES if any(sp["name"] == n for sp in FIELD_SPECS[st])) for st, names in _ADVANCED.items()}
for _st, _names in _ADVANCED.items():
    for _sp in FIELD_SPECS[_st]:
        if _sp["name"] in _names:
            _sp["advanced"] = True

# Growth, expansion, the solar-resource basis and the hybrid battery basis only feed reports or are ignored by the model (they never
# change the recommended equipment), so they are not
# asked for: the tier keeps the preset's values (see `_preset_goals`) and the form never sends them.
_HIDDEN_GOALS = {"growth_energy_pct", "growth_peak_pct", "expansion_provision", "solar_resource_basis", "battery_basis",
                 "night_cover_pct"}
for _st in list(FIELD_SPECS):
    FIELD_SPECS[_st] = [_sp for _sp in FIELD_SPECS[_st] if _sp["name"] not in _HIDDEN_GOALS]

_TIER_CLASS = {"off_grid": OffGridDesignTier, "hybrid": HybridDesignTier}


# ── small helpers ────────────────────────────────────────────────────────


def _system_type(blob: dict) -> str:
    return (blob.get("meta") or {}).get("system_type") or "grid_zero"


def _num(raw):
    """Form string -> float, blank/garbage -> None."""
    from webapp.wizard_steps.common import to_float

    return to_float(raw, None)


def _range(system_type: str, name: str) -> tuple:
    if name in dt.GOAL_RANGES[system_type]:
        return dt.GOAL_RANGES[system_type][name]
    if name == "reduction_target_pct":
        return dt.GOAL_RANGES["grid_zero"]["reduction_target_pct"]
    return (None, None)


def _tier_field_names(system_type: str) -> list[str]:
    return [f.name for f in dc_fields(_TIER_CLASS[system_type]) if f.name not in ("key", "label")]


def _tier_from_goals(system_type: str, goals: dict):
    base = dt.default_goals(system_type)
    changes = {k: goals.get(k) for k in _tier_field_names(system_type) if k in goals}
    return replace(base, key="C", label="Personalizado", **changes)


def _preset_goals(system_type: str, preset: str) -> dict:
    if preset == DATA_PRESET:
        return {**_preset_goals(system_type, "recomendado"), **_DATA_PRESET_GOALS[system_type]}
    tier = dt.goal_presets(system_type)[_PRESET_INDEX[preset]]
    goals = {k: getattr(tier, k) for k in _tier_field_names(system_type)}
    if system_type == "hybrid":
        goals["reduction_target_pct"] = None
    return goals


def _default_goals(system_type: str, daytime_fraction: float) -> dict:
    if system_type == "grid_zero":
        g = dt.grid_zero_default_goals(daytime_fraction)
        return {"reduction_target_pct": g.reduction_target_pct, "max_dc_ac_ratio": g.max_dc_ac_ratio, "max_system_kwp": None,
                "future_growth_pct": DEFAULT_FUTURE_GROWTH_PCT}
    return {**_preset_goals(system_type, _default_preset(system_type)), "future_growth_pct": DEFAULT_FUTURE_GROWTH_PCT,
            **({"max_fail_days_year": DEFAULT_MAX_FAIL_DAYS} if system_type == "off_grid" else {}),
            **({"outage_cover_pct": DEFAULT_OUTAGE_COVER_PCT, "night_cover_pct": DEFAULT_NIGHT_COVER_PCT} if system_type == "hybrid" else {}),
            "roof_area_m2": None, "roof_panel_w": DEFAULT_ROOF_PANEL_W,
            "roof_panel_len_m": dt.ROOF_DEFAULT_PANEL_LEN_M, "roof_panel_wid_m": dt.ROOF_DEFAULT_PANEL_WID_M, "roof_packing_pct": dt.ROOF_DEFAULT_PACKING_PCT}


def _default_preset(system_type: str) -> str:
    return DATA_PRESET if system_type in _DATA_PRESET_GOALS else "recomendado"


def _hybrid_daytime() -> float:
    """Hybrid's daytime share of consumption: the fleet's median (historical 45 % until the fleet data is ready)."""
    from calculations.fleet_shares import hybrid_defaults

    return hybrid_defaults()["daytime_fraction"]


def _default_assumptions(system_type: str) -> dict:
    if system_type == "off_grid":
        return {"peak_basis": "fleet"}                  # the inverter is sized for the fleet's measured peak (Oscar, 2026-12-07)
    if system_type != "hybrid":
        return {}
    from calculations.fleet_shares import hybrid_defaults

    d = hybrid_defaults()                               # the fleet's measured night share (historical 40 % until it is ready)
    return {"night_load_fraction": d["night_load_fraction"], "site_exports_to_grid": d["site_exports_to_grid"], "peak_basis": "fleet"}


def _match_preset(system_type: str, goals: dict) -> str:
    if system_type == "grid_zero":
        return "personalizado"
    for key in _preset_keys(system_type):
        want = _preset_goals(system_type, key)
        if all(goals.get(k) == v for k, v in want.items() if k != "reduction_target_pct"):
            return key
    return "personalizado"


# ── Grid Zero's AI daytime fraction (computed on first view, cached) ─────


def _estimate_daytime(loads: list, city: str) -> tuple[float, str]:
    """The real fleet's median daytime share when available, else the AI estimate from the loads list."""
    from calculations.fleet_shares import daytime_fraction_for

    return daytime_fraction_for(loads, city)


def _daytime(blob: dict, vid: str | None) -> dict:
    scratch = blob.get("scratch") or {}
    obj_scratch = scratch.get("obj") or {}
    loads = (scratch.get("s5") or {}).get("loads_data") or []
    city = (blob.get("site") or {}).get("city") or "Costa Rica"
    key = hashlib.sha1(json.dumps([loads, city], sort_keys=True, default=str).encode()).hexdigest()[:16]
    cached = obj_scratch.get("daytime") or {}
    if cached.get("key") == key and cached.get("fraction"):
        return cached
    fraction, note = _estimate_daytime(loads, city)
    fresh = {"key": key, "fraction": float(fraction), "note": note}
    if vid:
        draft.patch(vid, "scratch", {"obj": {**obj_scratch, "daytime": fresh}})
    return fresh


# ── sizing inputs read from the earlier steps ────────────────────────────


def _inputs(blob: dict, system_type: str, peak_basis: str | None = None) -> dict:
    """Everything the sweet-spot formulas need from Steps 3-5, or `missing` messages when something isn't there."""
    consumption = blob.get("consumption") or {}
    site = blob.get("site") or {}
    monthly = (site.get("pvgis_data") or {}).get("monthly_kwh_kwp") or []
    missing: list[str] = []

    if system_type == "grid_zero":
        # Grid Zero Step 6 falls back to 127 kWh/kWp/month when PVGIS isn't there; this block does the same.
        avg_kwh = float(consumption.get("avg_kwh") or 0)
        if avg_kwh <= 0:
            missing.append("Falta el consumo mensual promedio (Paso 5).")
        avg_irr = sum(monthly) / 12 if len(monthly) == 12 else 127.0
        return {"missing": missing, "avg_kwh_month": avg_kwh, "avg_irradiance_kwh_kwp_month": avg_irr,
                "site_lat": site.get("lat"), "site_lon": site.get("lon")}

    if len(monthly) != 12:
        missing.append("Falta la irradiancia PVGIS del sitio (Paso 3).")

    from calculations.load_profile_off_grid import compute_demand_load

    profile = consumption.get("profile") or {}
    lines = profile.get("lines") or []
    if not lines:
        missing.append("Falta el perfil de demanda diaria (Paso 5).")
    demand = compute_demand_load(lines) if lines else {"total_demand_kw": 0.0, "total_installed_kw": 0.0}
    peak = demand["total_demand_kw"]
    connected_kw = demand["total_installed_kw"]          # "Todo conectado a la vez": the plain sum of nameplates, no demand factors

    if system_type == "off_grid":
        daily = float(consumption.get("daily_kwh") or 0)
        if daily <= 0 and lines:
            missing.append("El consumo diario calculado es 0 (Paso 5).")
        # Same choice as Hybrid: the calculated peak ("everything on at once" with demand factors) or the fleet's measured peak for this
        # consumption (never below the biggest single load, never above the calculated one).
        if peak_basis is None:
            peak_basis = (effective_goals(blob)["assumptions"] or {}).get("peak_basis")
        design = None
        if peak_basis == "fleet" and lines and daily > 0:
            from calculations.fleet_peaks import design_peak_kw

            largest = max((float(l.get("connected_power_kw") or 0) for l in lines), default=0.0)
            design = design_peak_kw(peak, daily, largest)
        used = connected_kw if peak_basis == "connected" else (design["used_kw"] if design else peak)
        return {"missing": missing, "daily_kwh": daily, "peak_kw": used, "peak_calc_kw": peak, "peak_basis": peak_basis,
                "peak_design": design, "monthly_kwh_kwp": monthly,
                "daily_kwh_max": consumption.get("daily_kwh_max"), "site_lat": site.get("lat"), "site_lon": site.get("lon")}

    # hybrid — same derivation the generator's own test page uses for the whole-home figures
    # Same whole-home reading as Equipos' bill-savings estimate (hy_s5_demand.site_consumption): a main-panel BILL is the whole
    # house (backed-up loads included), a main-panel LOAD LIST is only the loads not on the backup panel. Before 2026-12-11 a bill
    # was added on top of the critical loads, counting them twice.
    from webapp.wizard_steps.hy_s5_demand import site_consumption

    site_month = site_consumption(consumption)
    critical_daily = site_month["critical"] / 30.4
    main_panel = consumption.get("main_panel") or {}
    main_daily = site_month["extra"] / 30.4
    if site_month["source"] == "loads" and (main_panel.get("profile") or {}).get("lines"):
        main_peak = compute_demand_load(main_panel["profile"]["lines"])["total_demand_kw"]
    else:
        # no load list for the main panel: its peak is the average power times how far the real fleet's daily peaks sit above
        # their average (measured; 3.0 only while the fleet cannot say)
        from calculations.fleet_peaks import typical_peak_ratio

        main_peak = (main_daily / 24.0) * typical_peak_ratio()
    # the inverter is sized for the critical peak: the calculated one ("everything on at once") or, if chosen, the fleet's measured
    # peak for this consumption (never below the biggest single load, never above the calculated one)
    if peak_basis is None:
        peak_basis = (effective_goals(blob)["assumptions"] or {}).get("peak_basis")
    design = None
    if peak_basis == "fleet" and lines:
        from calculations.fleet_peaks import design_peak_kw

        largest = max((float(l.get("connected_power_kw") or 0) for l in lines), default=0.0)
        # the fleet's sites are real consumption, so compare with the undiversified daily energy, not the factor-reduced one
        design = design_peak_kw(peak, float(consumption.get("daily_kwh") or critical_daily), largest)
    return {"missing": missing, "critical_daily_kwh": critical_daily,
            "critical_peak_kw": connected_kw if peak_basis == "connected" else (design["used_kw"] if design else peak),
            "critical_peak_calc_kw": peak, "peak_design": design, "peak_basis": peak_basis,
            "whole_home_daily_kwh": critical_daily + main_daily, "whole_home_peak_kw": peak + main_peak,
            "monthly_kwh_kwp": monthly, "site_lat": site.get("lat"), "site_lon": site.get("lon")}


# ── parsing, validation ──────────────────────────────────────────────────


_PEAK_BASES = ("fleet", "calculated", "connected")


def parse_form(system_type: str, form, base_goals: dict, base_assumptions: dict) -> tuple[dict, dict]:
    """Goals/assumptions as typed on screen. A blank number is None (validation reports it); an absent field keeps
    its previous value, so a partial POST can never wipe a goal."""
    goals = dict(base_goals)
    for spec in FIELD_SPECS[system_type]:
        key = f"g_{spec['name']}"
        if key not in form:
            continue
        raw = form.get(key)
        if spec["kind"] == _S:
            goals[spec["name"]] = (raw or "").strip() or None
        elif spec["name"] in _FLEET_GOAL_NAMES and _num(raw) is None:
            continue                                    # blank keeps the goal: only the fleet toggle turns the real data off
        else:
            goals[spec["name"]] = _num(raw)
    assumptions = dict(base_assumptions)
    if system_type == "off_grid" and form.get("a_peak_basis") in _PEAK_BASES:
        assumptions["peak_basis"] = form.get("a_peak_basis")
    if system_type == "hybrid":
        if "a_night_load_pct" in form:
            pct = _num(form.get("a_night_load_pct"))
            assumptions["night_load_fraction"] = None if pct is None else pct / 100.0
        assumptions["site_exports_to_grid"] = form.get("a_site_exports") == "on"
        if form.get("a_peak_basis") in _PEAK_BASES:
            assumptions["peak_basis"] = form.get("a_peak_basis")
    return goals, assumptions


def _hybrid_ceiling_pct(blob: dict | None) -> float:
    """Highest kWh reduction this hybrid site can reach without exporting (critical loads + daytime share of the rest), from the
    same whole-home reading Equipos uses (hy_s5_demand.site_consumption)."""
    from webapp.wizard_steps.hy_s5_demand import site_consumption

    site = site_consumption((blob or {}).get("consumption"))
    return dt.hybrid_reduction_ceiling_pct(site["critical"] / 30.4, site["whole"], _hybrid_daytime())


def _status(system_type: str, goals: dict, assumptions: dict, daytime_fraction: float, blob: dict | None = None) -> dict:
    """{"errors": [...], "needs_ack": bool, "ceiling_pct": float | None}. `blob` gives Hybrid its site's own ceiling."""
    if system_type == "grid_zero":
        g = dt.GridZeroGoals(
            reduction_target_pct=goals.get("reduction_target_pct"),
            max_dc_ac_ratio=goals.get("max_dc_ac_ratio"), max_system_kwp=goals.get("max_system_kwp"))
        st = dt.grid_zero_goal_status(g, daytime_fraction)
        errs = list(st["errors"])
        gr = goals.get("future_growth_pct")
        if gr is not None and not (0.0 <= gr <= 200.0):
            errs.append(f"future_growth_pct: el crecimiento futuro debe estar entre 0 y 200 % o quedar vacío (recibido {gr:g})")
        return {"errors": errs, "needs_ack": st["needs_acknowledgement"], "ceiling_pct": st["ceiling_pct"]}

    errors = dt.validate_goals(system_type, _tier_from_goals(system_type, goals))
    fd = goals.get("max_fail_days_year") if system_type == "off_grid" else None
    if fd is not None and not (0.0 <= fd <= 15.0):
        errors.append(f"max_fail_days_year: debe estar entre 0 y 15 días/año o quedar vacío (recibido {fd:g})")
    if system_type == "hybrid":
        for _k, _lab in (("outage_cover_pct", "cortes de red"), ("night_cover_pct", "noches")):
            v = goals.get(_k)
            if v is not None and not (50.0 <= v <= 99.0):
                errors.append(f"{_k}: % de {_lab} debe estar entre 50 y 99 o quedar vacío (recibido {v:g})")
    gr = goals.get("future_growth_pct")
    if gr is not None and not (0.0 <= gr <= 200.0):
        errors.append(f"future_growth_pct: el crecimiento futuro debe estar entre 0 y 200 % o quedar vacío (recibido {gr:g})")
    soc_t = goals.get("typical_min_soc_pct") if system_type == "off_grid" else None
    if soc_t is not None and not (30.0 <= soc_t <= 95.0):
        errors.append(f"typical_min_soc_pct: debe estar entre 30 y 95 % o quedar vacío (recibido {soc_t:g})")
    roof = goals.get("roof_area_m2")
    if roof is not None and roof <= 0:
        errors.append("roof_area_m2: debe ser mayor que 0 o quedar vacío")
    panel_w = goals.get("roof_panel_w")
    if panel_w is not None and not (200 <= panel_w <= 1000):
        errors.append(f"roof_panel_w: debe estar entre 200 y 1000 W (recibido {panel_w:g})")
    elif panel_w is None and roof is not None and roof > 0:
        errors.append("roof_panel_w: falta la potencia del panel para contar cuántos caben en el techo")
    for key, lo, hi, label in (("roof_panel_len_m", 0.5, 3.5, "largo del panel (m)"), ("roof_panel_wid_m", 0.5, 2.0, "ancho del panel (m)"),
                               ("roof_packing_pct", 30, 100, "techo aprovechable (%)")):
        v = goals.get(key)
        if v is not None and not (lo <= v <= hi):
            errors.append(f"{key}: {label} debe estar entre {lo:g} y {hi:g} (recibido {v:g})")
    needs_ack, ceiling = False, None
    if system_type == "hybrid":
        r = goals.get("reduction_target_pct")
        lo, hi = dt.GOAL_RANGES["grid_zero"]["reduction_target_pct"]
        ceiling = _hybrid_ceiling_pct(blob)
        if r is not None:
            if not (lo <= r <= hi):
                errors.append(f"reduction_target_pct: debe estar entre {lo:g} y {hi:g} (recibido {r:g})")
            elif r > ceiling + 1e-9:
                needs_ack = True
        night = assumptions.get("night_load_fraction")
        nlo, nhi = dt.NIGHT_LOAD_FRACTION_RANGE
        if night is None or not (nlo <= night <= nhi):
            errors.append(f"night_load_fraction: debe estar entre {nlo * 100:g}% y {nhi * 100:g}%")
    return {"errors": errors, "needs_ack": needs_ack, "ceiling_pct": ceiling}


# ── the sweet-spot block ─────────────────────────────────────────────────


def _fmt(value, nd=1):
    return "—" if value is None else f"{value:,.{nd}f}"


_COST_CACHE: dict = {}


def _unit_costs() -> tuple[float, float] | None:
    """(US$ per kWp of panels, US$ per kWh of battery): the catalog's median cost per unit. None when the catalog can't say."""
    import statistics
    import time

    hit = _COST_CACHE.get("v")
    if hit and time.time() - hit[0] < 600:
        return hit[1]
    try:
        from database import equipment_db

        pan = [float(p["cost_usd"]) / (float(p["wp"]) / 1000.0) for p in equipment_db.list_panels() if p.get("cost_usd") and p.get("wp")]
        bat = [float(b["cost_usd"]) / float(b["capacity_kwh"]) for b in equipment_db.list_batteries() if b.get("cost_usd") and b.get("capacity_kwh")]
        val = (statistics.median(pan), statistics.median(bat)) if pan and bat else None
    except Exception:                                   # noqa: BLE001
        val = None
    _COST_CACHE["v"] = (time.time(), val)
    return val


def _growth_factor(goals: dict, inputs: dict) -> float:
    """How much more daily consumption the Máximo column is sized for: the "crecimiento futuro" goal (default +30 %), or the declared
    maximum consumption when that is bigger."""
    g = goals.get("future_growth_pct")
    f = 1.0 + (DEFAULT_FUTURE_GROWTH_PCT if g is None else float(g)) / 100.0
    dmax, daily = inputs.get("daily_kwh_max"), float(inputs.get("daily_kwh") or 0)
    if dmax and daily > 0:
        f = max(f, float(dmax) / daily)
    return f


OPTIMO_MIN_STEP = 1.15        # Óptimo is at least 15 % more array AND battery than Mínimo, even when the share alone asks for less
# Mínimo (off-grid and hybrid): on a normal day the system serves the estimated load AND the sun recharges the bank to 100 % (Oscar,
# 2026-12-09). "Every day" is measured as at least this share of the days (rainy days cannot fill any reasonable bank)...
RECHARGE_FULL_PCT = 95.0
# ...and the load is fully served on the same share of the days (off-grid): at most this many days a year without full service.
MIN_FAIL_DAYS_YEAR = round(365.0 * (100.0 - RECHARGE_FULL_PCT) / 100.0, 2)


def _fleet_mix(daily: float) -> tuple[float, float] | None:
    """(kWp, kWh) the healthy fleet sites use for this daily consumption (median): the panel/battery mix the three columns scale."""
    try:
        from calculations import fleet_reference as fr

        sg = fr.reference_class(fr.load_fleet(), system_type="off_grid", daily_kwh=float(daily)).get("suggestion") or {}
        k, b = (sg.get("kwp") or {}).get("median"), (sg.get("battery_nominal_kwh") or {}).get("median")
        return (float(k), float(b)) if k and b else None
    except Exception:                                   # noqa: BLE001
        return None


def _apply_reliability(band: dict, goals: dict, inputs: dict) -> dict:
    """Off-Grid "días al año sin cubrir" goal, with the real weather of the site's zone and the fleet's load patterns. The three
    columns mean (Oscar, 2026-12-08 / 2026-12-09):
      Mínimo — on a normal day it serves the estimated load and the sun recharges the bank to 100 % (both on at least
               RECHARGE_FULL_PCT % of the days) for a typical household (half of the fleet's patterns): the budget option.
      Óptimo — also meets the "días al año sin cubrir" goal (none in the worst year) for 3 in 4 patterns (cloudy stretches,
               heavier-use days), still recharging daily, at least +15 % over Mínimo.
      Máximo — the Óptimo rule with today's consumption x "crecimiento futuro", at least that much over Óptimo.
    Panels and battery always grow TOGETHER, in the mix the healthy fleet uses for this consumption (`fleet_simulation.scaled_design`):
    a bigger bank is a load the array must recharge the next day. Without a fleet mix the cheapest Óptimo's mix is used. Adds
    `rel_goal` to each column; no goal, no history for the zone or no prices -> band unchanged."""
    goal = goals.get("max_fail_days_year")
    if goal is None:
        return band
    try:
        from calculations import fleet_simulation as fs

        ds, costs = fs.get_dataset(), _unit_costs()
        zone = fs.nearest_zone(ds, inputs.get("site_lat"), inputs.get("site_lon")) if ds else None
        if not (zone and costs and ds.get("k")):
            return band
        daily = float(inputs["daily_kwh"])
        growth = _growth_factor(goals, inputs)
        kw = dict(usd_per_kwp=costs[0], usd_per_kwh=costs[1])
        mix = _fleet_mix(daily)
        if mix is None:                                 # no comparable fleet sites: the mix of the cheapest Óptimo
            top = max(c["system_kw"] for c in band.values())
            r = fs.cheapest_design(ds, zone, daily, {"optimo": {"days": float(goal), "worst": worst_year_goal(goals), "share": fs.TIER_SHARE_PCT["optimo"],
                                                                "kwp_min": 0.0, "kwh_min": 0.0}}, kwp_max=top * 1.8, **kw)
            mix = (r["optimo"]["kwp"], r["optimo"]["battery_kwh"]) if r else None
        if mix is None:
            return band
        days, full = float(goal), RECHARGE_FULL_PCT
        piso = fs.scaled_design(ds, zone, daily, *mix, days=MIN_FAIL_DAYS_YEAR, worst=float("inf"), share_pct=fs.TIER_SHARE_PCT["piso"],
                                full_pct=full, **kw)
        optimo = piso and fs.scaled_design(ds, zone, daily, *mix, days=days, worst=worst_year_goal(goals), share_pct=fs.TIER_SHARE_PCT["optimo"],
                                           f_min=piso["scale"] * OPTIMO_MIN_STEP, full_pct=full, **kw)
        techo = optimo and fs.scaled_design(ds, zone, daily * growth, *mix, days=days, worst=worst_year_goal(goals), share_pct=fs.TIER_SHARE_PCT["optimo"],
                                            f_min=optimo["scale"] * growth, full_pct=full, **kw)
        res = {"piso": piso, "optimo": optimo, "techo": techo} if techo else None
    except Exception:                                   # noqa: BLE001 — best-effort, Objetivos never breaks on it
        return band
    if not res:
        return band
    res["piso"]["daily_kwh"] = res["optimo"]["daily_kwh"] = daily
    res["techo"] = {**res["techo"], "daily_kwh": daily * growth, "growth_pct": (growth - 1.0) * 100.0}
    out = {}
    for name, col in band.items():
        col, r = dict(col), res[name]
        scale = r["kwp"] / col["system_kw"] if col["system_kw"] else 1.0
        col["target_daily_generation_kwh"] = col["target_daily_generation_kwh"] * scale
        if col.get("worst_month_load_coverage") is not None:
            col["worst_month_load_coverage"] *= scale
            col["worst_month_covers_load"] = col["worst_month_load_coverage"] >= 1.0
        if col["battery_nominal_kwh"]:
            col["battery_usable_kwh"] = col["battery_usable_kwh"] * r["battery_kwh"] / col["battery_nominal_kwh"]
        col["system_kw"], col["battery_nominal_kwh"], col["rel_goal"] = r["kwp"], r["battery_kwh"], r
        out[name] = col
    # Inverter in the same order: Máximo carries the grown peak.
    out["optimo"]["inverter_kw"] = max(out["optimo"]["inverter_kw"], out["piso"]["inverter_kw"])
    out["techo"]["inverter_kw"] = max(out["techo"]["inverter_kw"], out["optimo"]["inverter_kw"] * growth)
    return out


def _apply_grid_zero_climate(band: dict, goals: dict, inputs: dict) -> dict:
    """Grid Zero with the zone's real weather, the site's load replayed hour by hour against 5 years of sun with zero export
    (`fleet_simulation.grid_zero_size`). The three columns mean the same as in Off-Grid (Oscar, 2026-12-08):
      Mínimo — the smallest array that reaches the reduction goal in an average year: the budget option.
      Óptimo — reaches it even in the worst of the years, and at least +15 % over Mínimo.
      Máximo — the Óptimo array for today's consumption x "crecimiento futuro".
    Each column gets `climate` (what it delivers with today's load) and `check` (the test it is judged by). No history for the zone ->
    band unchanged (the monthly-average formula, goal -10 / goal / +10 points)."""
    try:
        from calculations import fleet_simulation as fs

        ds = fs.get_dataset()
        zone = fs.nearest_zone(ds, inputs.get("site_lat"), inputs.get("site_lon")) if ds else None
        if not (zone and ds.get("k")):
            return band
        daily = float(inputs["avg_kwh_month"]) / 30.4
        ratio = float(goals["max_dc_ac_ratio"])
        cap = goals.get("max_system_kwp")
        base = band["optimo"]
        goal = float(base["reduction_target_pct"])
        eff = min(goal, float(base["ceiling_pct"]))
        growth = _growth_factor(goals, inputs)
        mean_r = fs.grid_zero_size(ds, zone, daily, eff, ratio, "mean")
        worst_r = fs.grid_zero_size(ds, zone, daily, eff, ratio, "worst")
        if not (mean_r and worst_r):
            return band
        k_min = mean_r["kwp"]
        k_opt = max(worst_r["kwp"], k_min * OPTIMO_MIN_STEP) if mean_r["reached"] else k_min
        sizes = {"piso": k_min, "optimo": k_opt, "techo": k_opt * growth}
        out = {}
        for name, kwp in sizes.items():
            capped = cap is not None and kwp > float(cap)
            kwp = float(cap) if capped else kwp
            r = fs.grid_zero_reduction(ds, zone, daily, kwp, ratio) or {}
            if name == "piso":
                chk = {"basis": "mean", "value": r.get("mean_pct")}
            elif name == "optimo":
                chk = {"basis": "worst", "value": r.get("worst_pct")}
            else:
                g = fs.grid_zero_reduction(ds, zone, daily * growth, kwp, ratio) or {}
                chk = {"basis": "worst_growth", "value": g.get("worst_pct"), "growth_pct": (growth - 1.0) * 100.0}
            chk["target"] = eff
            chk["met"] = chk["value"] is not None and chk["value"] >= eff - 0.05
            out[name] = {**base, "system_kw": kwp, "inverter_kw": kwp / ratio, "reduction_pct": r.get("mean_pct"), "capped_by_max_kwp": capped,
                         "check": chk,
                         "climate": {"worst_pct": r.get("worst_pct"), "use_pct": r.get("use_pct"), "zone_label": r.get("zone_label") or mean_r.get("zone_label"),
                                     "years": r.get("years") or mean_r.get("years"), "reached": mean_r["reached"] and not capped,
                                     "formula_kwp": base["system_kw"]}}
        return out
    except Exception:                                   # noqa: BLE001 — best-effort, Objetivos never breaks on it
        return band


HYBRID_OPTIMO_STEP_PTS = 5.0      # Óptimo asks this many more points of outages (and nights) than the goal: margin for the long ones


def _apply_hybrid_reliability(band: dict, goals: dict, inputs: dict) -> dict:
    """Hybrid scenarios, same meaning as Off-Grid's (Oscar, 2026-12-08):
      Mínimo — the user's goals, just met: the panels the kWh-reduction / coverage goal asks for (more when the sun must refill the
               bank to 100 % on RECHARGE_FULL_PCT % of the days: the grid never charges it) and the smallest battery that meets the
               outage / night goals (real weather of the zone + the fleet's real grid outages; without them, the backup / cycling-night
               formulas). The budget option.
      Óptimo — margin for long outages and bad stretches: the battery for the goal + 5 points, and at least +15 % over Mínimo; panels grow
               in the same proportion (a bigger bank has to be recharged).
      Máximo — Óptimo x "crecimiento futuro" (panels and battery), checked with that much more critical load.
    The inverter keeps the Mínimo <= Óptimo <= Máximo order and Máximo carries the grown peak. Adds `rel_goal` (simulation results, when
    the zone and the outages allow) and `check` to each column; `growth_pct` to Máximo."""
    out_goal, night_goal, red_goal = goals.get("outage_cover_pct"), goals.get("night_cover_pct"), goals.get("reduction_target_pct")
    growth = _growth_factor(goals, inputs)
    opt0 = band["optimo"]
    kwp_min = float(opt0["system_kw"])
    b_formula = float(opt0["battery_nominal_kwh"] or 0.0)
    crit = float(inputs["critical_daily_kwh"])
    reserve = float(goals.get("reserve_soc_pct") or 30.0)
    len_m, wid_m, packing = dt.roof_geometry(goals)
    cap = dt.roof_capacity_kwp(goals.get("roof_area_m2"), goals.get("roof_panel_w"), len_m, wid_m, packing)

    def _sim_kwp(k):
        return min(k, float(cap)) if cap else k

    def _clip(x):
        return None if not x else min(99.0, max(50.0, float(x)))

    targets = {"piso": {"outage_pct": _clip(out_goal), "night_pct": _clip(night_goal)},
               "optimo": {"outage_pct": _clip(out_goal and float(out_goal) + HYBRID_OPTIMO_STEP_PTS),
                          "night_pct": _clip(night_goal and float(night_goal) + HYBRID_OPTIMO_STEP_PTS)}}
    targets["techo"] = dict(targets["optimo"])
    fs = ds = zone = res = None
    if out_goal or night_goal:
        try:
            from calculations import fleet_simulation as fs

            ds = fs.get_dataset()
            zone = fs.nearest_zone(ds, inputs.get("site_lat"), inputs.get("site_lon")) if ds else None
            if zone and ds.get("k") and ds.get("hybrid"):
                res = fs.hybrid_battery_for(ds, zone, crit, _sim_kwp(kwp_min), reserve,
                                            {n: targets[n] for n in ("piso", "optimo")})
        except Exception:                               # noqa: BLE001 — best-effort, Objetivos never breaks on it
            res = None
    b_min = res["piso"]["kwh"] if res else b_formula     # with real outages the formulas (backup / cycling nights) no longer set the size
    if res:                                             # the sun alone must refill that bank on a normal day (the grid never charges it)
        try:
            k_rech = fs.hybrid_kwp_for_recharge(ds, zone, crit, b_min, reserve, RECHARGE_FULL_PCT)
            if k_rech and k_rech > kwp_min:
                kwp_min = k_rech
        except Exception:                               # noqa: BLE001
            pass
    b_need = max(b_min, res["optimo"]["kwh"]) if res else b_min
    f = max(OPTIMO_MIN_STEP, b_need / b_min if b_min > 0 else 1.0)
    sizes = {"piso": (kwp_min, b_min), "optimo": (kwp_min * f, b_min * f), "techo": (kwp_min * f * growth, b_min * f * growth)}

    evals = None
    if res:
        try:
            now = fs.hybrid_evaluate(ds, zone, crit, [(_sim_kwp(sizes[n][0]), sizes[n][1]) for n in ("piso", "optimo")], reserve)
            grown = fs.hybrid_evaluate(ds, zone, crit * growth, [(_sim_kwp(sizes["techo"][0]), sizes["techo"][1])], reserve)
            evals = {"piso": now[0], "optimo": now[1], "techo": grown[0]} if now and grown else None
        except Exception:                               # noqa: BLE001
            evals = None

    deliverable = (float(opt0["target_daily_generation_kwh"]) / kwp_min) if kwp_min > 0 else 0.0
    out = {}
    for name, (kwp, batt) in sizes.items():
        col = dict(band[name])
        src = opt0
        col["system_kw"], col["battery_nominal_kwh"] = kwp, batt
        col["target_daily_generation_kwh"] = kwp * deliverable
        col["pv_driven_by"], col["battery_driven_by"] = src.get("pv_driven_by"), src.get("battery_driven_by")
        col["kwh_reduction_pct_at_size"] = dt.hybrid_reduction_pct(kwp, deliverable, crit, float(inputs["whole_home_daily_kwh"]) * 30.4,
                                                                    float(src["assumptions"]["daytime_fraction"])) if deliverable > 0 else src["kwh_reduction_pct_at_size"]
        col["assumptions"] = src["assumptions"]
        col["check"] = {"reduction_goal": red_goal, "growth_pct": (growth - 1.0) * 100.0 if name == "techo" else None}
        if evals:
            e = evals[name]
            t = targets[name]
            met = all(v is None or (e[key] is not None and e[key] >= v - 0.5)
                      for key, v in (("outage_cover_pct", t["outage_pct"]), ("nights_ok_pct", t["night_pct"])))
            col["rel_goal"] = {**e, "outage_target": t["outage_pct"], "night_target": t["night_pct"], "met": met,
                               "from_kwh": b_formula, "to_kwh": batt, "raised": batt > b_formula + 1e-9,
                               "growth_pct": col["check"]["growth_pct"]}
        out[name] = col
    out["optimo"]["inverter_kw"] = max(out["optimo"]["inverter_kw"], out["piso"]["inverter_kw"])
    out["techo"]["inverter_kw"] = max(out["techo"]["inverter_kw"], out["optimo"]["inverter_kw"] * growth)
    return out


def _apply_typical_soc(band: dict, target_pct, daily_kwh: float) -> dict:
    """Off-Grid "nivel mínimo típico" goal: each column's battery grows, when needed, to the smallest bank whose typical daily low
    stays at or above the goal — replayed against the fleet's real sun and load patterns (`fleet_simulation`). Adds `soc_goal` to the
    column: {"target", "from_kwh", "to_kwh", "status": "raised" | "met" | "unattainable" | "pending"}. No goal -> band unchanged."""
    if not target_pct:
        return band
    try:
        from calculations import fleet_simulation as fs

        ds = fs.get_dataset()
    except Exception:                                   # noqa: BLE001 — best-effort, never block Objetivos
        ds = None
    # One requirement, measured with the Punto óptimo's array and applied to all three columns, so Piso <= Óptimo <= Techo
    # still holds for the battery (a smaller array would otherwise ask for a bigger bank than the optimum).
    res = None
    if ds is not None and ds.get("k"):
        try:
            res = fs.battery_for_typical_soc(ds, float(daily_kwh), float(band["optimo"]["system_kw"]), float(target_pct))
        except Exception:                               # noqa: BLE001
            res = None
    out = {}
    for name, col in band.items():
        col = dict(col)
        goal = {"target": float(target_pct), "from_kwh": col["battery_nominal_kwh"], "to_kwh": col["battery_nominal_kwh"], "status": "pending"}
        if res is not None:
            need = res["kwh"]
            if need is None:
                goal["status"] = "unattainable"
            elif need > col["battery_nominal_kwh"] + 1e-9:
                col["battery_nominal_kwh"], goal["to_kwh"], goal["status"] = need, need, "raised"
            else:
                goal["status"] = "met"
        col["soc_goal"] = goal
        out[name] = col
    return out


def _raw_band(system_type: str, goals: dict, assumptions: dict, inputs: dict, daytime_fraction: float):
    """(band, goals object) — the numeric Piso / Punto óptimo / Techo targets, shared by the display block below
    and by the goals-vs-design check at Equipos so the two always judge against the same numbers."""
    if system_type == "grid_zero":
        g = dt.GridZeroGoals(
            reduction_target_pct=float(goals["reduction_target_pct"]), max_dc_ac_ratio=float(goals["max_dc_ac_ratio"]),
            max_system_kwp=goals.get("max_system_kwp"))
        band = dt.grid_zero_target_band(
            g, avg_kwh_month=inputs["avg_kwh_month"],
            avg_irradiance_kwh_kwp_month=inputs["avg_irradiance_kwh_kwp_month"], daytime_fraction=daytime_fraction)
        return _apply_grid_zero_climate(band, goals, inputs), g
    tier = _tier_from_goals(system_type, goals)
    if system_type == "off_grid":
        band = dt.offgrid_target_band(tier, daily_kwh=inputs["daily_kwh"], peak_kw=inputs["peak_kw"],
                                      monthly_kwh_kwp=inputs["monthly_kwh_kwp"])
        band = _apply_reliability(band, goals, inputs)
        return _apply_typical_soc(band, goals.get("typical_min_soc_pct"), inputs["daily_kwh"]), tier
    kw = dict(critical_daily_kwh=inputs["critical_daily_kwh"], critical_peak_kw=inputs["critical_peak_kw"],
              whole_home_daily_kwh=inputs["whole_home_daily_kwh"], whole_home_peak_kw=inputs["whole_home_peak_kw"],
              monthly_kwh_kwp=inputs["monthly_kwh_kwp"], daytime_fraction=_hybrid_daytime(),
              night_load_fraction=assumptions.get("night_load_fraction"))
    band = dt.hybrid_target_band(tier, reduction_target_pct=goals.get("reduction_target_pct"), **kw)
    return _apply_hybrid_reliability(band, goals, inputs), tier


def _roof_rows_notes(cols: list, goals: dict, inputs: dict, daily_kwh: float | None):
    """(extra rows (list) | None, notes, short warning | None) for the optional roof-area goal. The uncapped target stays on its own row; this row shows what
    the roof can hold next to it, and the note says what the cap does to PV coverage."""
    panel_w = goals.get("roof_panel_w")
    len_m, wid_m, packing = dt.roof_geometry(goals)
    cap = dt.roof_capacity_kwp(goals.get("roof_area_m2"), panel_w, len_m, wid_m, packing)
    if cap is None:
        return None, [], None
    fit = [_fmt(min(c["system_kw"], cap)) for c in cols]
    extra = [(_fmt(c["system_kw"] - cap) if c["system_kw"] > cap + 1e-9 else "—") for c in cols]
    row = [{"label": "Caben en el techo", "unit": "kWp", "values": fit, "sub": "ok"},
           {"label": "NO caben (necesitan espacio extra)", "unit": "kWp", "values": extra, "sub": "extra"}]
    n_panels = dt.roof_panels_fit(goals.get("roof_area_m2"), len_m, wid_m, packing)
    notes = [f"Techo de {_fmt(goals['roof_area_m2'], 0)} m² con {_fmt(packing, 0)}% aprovechable y paneles de {_fmt(len_m, 2)} × {_fmt(wid_m, 2)} m: "
             f"caben {n_panels} paneles de {_fmt(panel_w, 0)} W ≈ {_fmt(cap)} kWp. La cantidad real se define con el panel que elijas en Equipos."]
    optimo = cols[1]["system_kw"]
    warn = None
    if optimo > cap + 1e-9:
        warn = (f"El punto óptimo ({_fmt(optimo)} kWp) no cabe en el techo: máximo {_fmt(cap)} kWp"
                + (f" (≈{n_panels} paneles de {_fmt(panel_w, 0)} W)." if n_panels is not None else "."))
        msg = f"El punto óptimo ({_fmt(optimo)} kWp) NO cabe en el techo: el máximo es {_fmt(cap)} kWp."
        monthly = inputs.get("monthly_kwh_kwp") or []
        if daily_kwh and len(monthly) == 12:
            ys = dt.daily_yield_stats(monthly)
            pr = dt._HEALTHY_ARRAY_PR
            cov = cap * ys.avg_daily_yield * pr / daily_kwh
            worst = cap * ys.worst_daily_yield * pr / daily_kwh
            msg += (f" Con ese tope la cobertura FV es {_fmt(cov, 2)}× el consumo diario (objetivo {_fmt(optimo * ys.avg_daily_yield * pr / daily_kwh, 2)}×) "
                    f"y en el peor mes el arreglo cubre {_fmt(worst, 2)}×. Opciones: más batería, generador/red de apoyo, "
                    "reducir cargas o instalar parte en suelo.")
            warn += f" Con ese tope la cobertura baja a {_fmt(cov, 2)}× el consumo (objetivo {_fmt(optimo * ys.avg_daily_yield * pr / daily_kwh, 2)}×)."
        notes.append(msg)
    return row, notes, warn


def _basis_label(inputs: dict) -> str:
    """Short name of where the design peak came from, for the one-line summary."""
    if inputs.get("peak_basis") == "connected":
        return "todo conectado"
    if (inputs.get("peak_design") or {}).get("basis") == "fleet":
        return "medido en flota"
    return "con factores de demanda"


def _block(system_type: str, goals: dict, assumptions: dict, inputs: dict, daytime_fraction: float) -> dict | None:
    """Piso / Punto óptimo / Techo table + the assumptions behind it. None when the inputs aren't there yet."""
    if inputs["missing"]:
        return None
    band, goal_obj = _raw_band(system_type, goals, assumptions, inputs, daytime_fraction)
    if system_type == "grid_zero":
        cols = [band["piso"], band["optimo"], band["techo"]]
        rows = [
            {"label": "Paneles (potencia DC)", "unit": "kWp", "values": [_fmt(c["system_kw"]) for c in cols], "key": "kwp"},
            {"label": "Inversor (potencia AC)", "unit": "kW", "values": [_fmt(c["inverter_kw"]) for c in cols]},
            {"label": "Reducción de kWh que entrega", "unit": "%", "values": [_fmt(c["reduction_pct"]) for c in cols]},
        ]
        clim = band["optimo"].get("climate")
        if all(c.get("check") for c in cols):
            chk = [c["check"] for c in cols]
            gpct = _fmt(chk[2].get("growth_pct"), 0)
            rows += [{"label": "Reducción con la que se prueba cada columna", "unit": "%", "values": [_fmt(k["value"]) for k in chk],
                      "met": [k["met"] for k in chk], "goal": [_fmt(chk[1]["target"], 0)] * 3,
                      "legend": (f"✓ llega a la meta de {_fmt(chk[1]['target'], 0)} %: en un año promedio (Mínimo) · en el peor de los {_yrs()} (Óptimo) · "
                                 f"en el peor año con {gpct} % más consumo (Máximo)")}]
        if all(c.get("climate") for c in cols):
            rows += [{"label": f"Peor de los {_yrs()}", "unit": "%", "values": [_fmt(c["climate"]["worst_pct"]) for c in cols], "sub": "extra"},
                     {"label": "Parte de lo que producen los paneles que se aprovecha", "unit": "%",
                      "values": [_fmt(c["climate"]["use_pct"], 0) for c in cols], "sub": "extra"}]
        notes = [f"Máximo alcanzable sin baterías: {_fmt(band['optimo']['ceiling_pct'])}% — solo el consumo diurno "
                 f"({_fmt(daytime_fraction * 100, 0)}% del total) puede servirse con solar sin exportar.",
                 (f"Hora por hora con {clim['years']} años de clima real de {clim['zone_label']} y cero exportación: el sol no coincide con el consumo, "
                  f"así que se necesita más panel que con el promedio mensual ({_fmt(clim['formula_kwp'])} kWp en el punto óptimo con ese modelo)."
                  if clim else "Modelo de promedio mensual con cero exportación, el mismo que usa el paso de Equipos.")]
        if not band["optimo"]["attainable"]:
            notes.append("La meta excede ese máximo: el tamaño mostrado entrega el máximo, no la meta.")
        elif clim and not clim["reached"] and not band["optimo"]["capped_by_max_kwp"]:
            notes.append("Con el clima y los consumos reales ni el arreglo más grande de la simulación llega a la meta: baja la meta.")
        if band["optimo"]["capped_by_max_kwp"]:
            notes.append("El tope de tamaño limita el sistema; la reducción mostrada es la que entrega ese tope.")
        avg = float(inputs["avg_kwh_month"])
        summary = [("Consumo", f"{_fmt(avg, 0)} kWh/mes"), ("Meta", f"{_fmt(float(goals['reduction_target_pct']), 0)} % menos kWh"),
                   ("Máximo sin baterías", f"{_fmt(band['optimo']['ceiling_pct'], 0)} %")]
        if clim:
            summary.append(("Clima", f"{clim['zone_label']} ({clim['years']} años)"))
        rule = ("Regla de diseño: Mínimo es el arreglo más chico que llega a la meta en un año promedio; Óptimo llega también en el peor año y es "
                f"al menos 15 % más grande que el Mínimo; Máximo es el Óptimo con {_fmt((_growth_factor(goals, inputs) - 1) * 100, 0)} % más consumo. "
                "Sin baterías y sin exportar, cada panel extra se aprovecha menos.") if band["optimo"].get("check") else ""
        return {"rows": rows, "notes": notes, "headline": notes[0] + (" " + rule if rule else ""), "warnings": notes[2:],
                "details": [notes[1]] + ([rule] if rule else []), "summary": summary}

    tier = goal_obj
    if system_type == "off_grid":
        cols = [band["piso"], band["optimo"], band["techo"]]
        rows = [
            {"label": "Paneles (potencia DC)", "unit": "kWp", "values": [_fmt(c["system_kw"]) for c in cols], "key": "kwp"},
            {"label": "Batería (capacidad nominal)", "unit": "kWh", "values": [_fmt(c["battery_nominal_kwh"]) for c in cols], "key": "battery"},
            {"label": "Inversor (potencia AC continua)", "unit": "kW", "values": [_fmt(c["inverter_kw"]) for c in cols], "key": "inverter"},
        ]
        if all(c.get("rel_goal") for c in cols):
            if all(c["rel_goal"].get("served_pct") is not None for c in cols):
                gp = _fmt(cols[2]["rel_goal"].get("growth_pct") or 0, 0)
                rows += [{"label": "Hogares de la flota que cubre", "unit": "%",
                          "values": [_fmt(c["rel_goal"]["served_pct"], 0) for c in cols],
                          "met": [c["rel_goal"]["served_pct"] >= c["rel_goal"]["share_pct"] - 1e-9 for c in cols],
                          "goal": [_fmt(c["rel_goal"]["share_pct"], 0) for c in cols],
                          "hint": f"Con {_yrs()} de clima real y el consumo de cada hogar de la flota. ✓ = cumple la meta de esa columna.",
                          "legend": (f"✓ Mínimo: en la mitad de los hogares abastece la carga y recarga la batería al 100 % al menos el "
                                     f"{_fmt(RECHARGE_FULL_PCT, 0)} % de los días · Óptimo: además {_days_goal_text(goals)} "
                                     f"en 3 de cada 4 hogares · Máximo: lo mismo con {gp} % más consumo")}]
                if all(c["rel_goal"].get("full_days_pct") is not None for c in cols):
                    rows.append({"label": "Días que la batería se recarga al 100 %", "unit": "%",
                                 "values": [_fmt(c["rel_goal"]["full_days_pct"], 0) for c in cols],
                                 "met": [c["rel_goal"]["full_days_pct"] >= RECHARGE_FULL_PCT - 0.05 for c in cols],
                                 "goal": [_fmt(RECHARGE_FULL_PCT, 0)] * 3,
                                 "hint": "Con el sol de la zona; los paneles recargan el banco (la red no lo carga). Hogar en la posición de cada columna."})
            else:
                rows += [{"label": f"Días sin energía al año (promedio de {_yrs()})", "unit": "días", "values": [_fmt(c["rel_goal"]["days_year"]) for c in cols]},
                         {"label": f"Peor de los {_yrs()}", "unit": "días", "values": [_fmt(c["rel_goal"]["days_year_worst"], 0) for c in cols], "sub": "extra"}]
        roof_row, roof_notes, roof_warn = _roof_rows_notes(cols, goals, inputs, inputs["daily_kwh"])
        if roof_row:
            rows[1:1] = roof_row
        a = band["optimo"]["assumptions"]
        pk_note = (f" (todo conectado a la vez; con factores de demanda {_fmt(inputs['peak_calc_kw'])} kW)" if inputs.get("peak_basis") == "connected"
                   else f" (medido en flota; con factores de demanda {_fmt(inputs['peak_calc_kw'])} kW)"
                   if (inputs.get("peak_design") or {}).get("basis") == "fleet" else "")
        notes = [f"Consumo {_fmt(inputs['daily_kwh'])} kWh/día · pico {_fmt(inputs['peak_kw'])} kW{pk_note}.", *roof_notes,
                 f"Batería con DoD de referencia {_fmt(a['reference_battery_dod_pct'], 0)}% (ventana usable {_fmt(a['usable_window_pct'], 0)}%); "
                 "el DoD real se aplica al elegir la batería.",
                 f"Paneles según el rendimiento promedio anual × PR {a['array_pr']}. Inversor = pico ÷ {_fmt(a['inverter_loading_target_pct'], 0)}%."]
        if not band["optimo"]["worst_month_covers_load"]:
            notes.append("En el peor mes el arreglo recomendado no alcanza a cubrir el consumo diario.")
        soc_warn, soc_text = [], ""
        rg = band["optimo"].get("rel_goal")
        if rg:
            if rg.get("share_pct"):
                soc_text = (f"Regla de diseño: con {rg['years']} años de clima real de {rg['zone_label']}, cada columna se prueba con el patrón de consumo de "
                            f"cada uno de los {rg['patterns']} hogares de la flota. Paneles y batería crecen juntos, en la proporción que usan los sistemas sanos "
                            f"de la flota (una batería más grande hay que recargarla al día siguiente). Mínimo: en un día normal abastece la carga y "
                            f"recarga la batería al 100 % ({_fmt(RECHARGE_FULL_PCT, 0)} % de los días, en la mitad de los hogares). "
                            f"Punto óptimo: además cumple la meta de días sin cubrir en 3 de cada 4 hogares y es al menos 15 % más que el Mínimo. Máximo: lo mismo que el óptimo con "
                            f"{_fmt(band['techo'].get('rel_goal', {}).get('growth_pct') or 0, 0)} % más consumo. ")
            else:
                soc_text = (f"Regla de diseño: ningún día sin energía en los años de clima real. La combinación más barata que la cumple en {rg['zone_label']} "
                            f"({rg['years']} años) es {_fmt(band['optimo']['system_kw'])} kWp y {_fmt(band['optimo']['battery_nominal_kwh'])} kWh "
                            f"({_fmt(rg['days_year'])} días/año; peor año {_fmt(rg['days_year_worst'], 0)}). ")
            if not rg["met"]:
                soc_warn.append("Ninguna combinación de la búsqueda llega a la meta en la parte de los hogares de la flota pedida: revisa el techo disponible o la carga.")
        g_opt = band["optimo"].get("soc_goal")
        if g_opt:
            if g_opt["status"] == "raised":
                soc_text += (f"Nivel mínimo típico {_fmt(g_opt['target'], 0)} %: la batería sube de {_fmt(g_opt['from_kwh'])} a {_fmt(g_opt['to_kwh'])} kWh "
                                "(punto óptimo) para que en un día normal no baje de ahí, según el clima y los consumos reales de la flota.")
            elif g_opt["status"] == "met":
                soc_text += f"Nivel mínimo típico {_fmt(g_opt['target'], 0)} %: ya se cumple con la batería del punto óptimo (no la agranda)."
            elif g_opt["status"] == "unattainable":
                soc_warn.append(f"Ninguna batería razonable logra un nivel mínimo típico de {_fmt(g_opt['target'], 0)} % con estos paneles: sube la cobertura FV o baja la meta.")
            else:
                soc_text += "Nivel mínimo típico: la prueba con datos de la flota se está preparando; recarga en un momento y la batería se ajusta."
        dmax = inputs.get("daily_kwh_max")
        if dmax and inputs["daily_kwh"] > 0:
            # Same goals, same formulas, only the load basis changes -> the all-at-maximum case for comparison.
            mx = dt.offgrid_targets(tier, daily_kwh=dmax, peak_kw=inputs["peak_kw"], monthly_kwh_kwp=inputs["monthly_kwh_kwp"])
            notes.insert(1, f"Base de consumo: USO ESPERADO ({_fmt(inputs['daily_kwh'])} kWh/día). Si todo se usara al máximo declarado: "
                            f"{_fmt(dmax)} kWh/día → {_fmt(mx['system_kw'])} kWp de paneles y {_fmt(mx['battery_nominal_kwh'])} kWh de batería (punto óptimo).")
        warnings = ([roof_warn] if roof_warn else []) + soc_warn + (["En el peor mes el arreglo recomendado no alcanza a cubrir el consumo diario."]
                                                                    if not band["optimo"]["worst_month_covers_load"] else [])
        details = [n for n in notes[1:] if not n.startswith("En el peor mes el arreglo recomendado")]
        rg0 = band["optimo"].get("rel_goal") or {}
        summary = [("Consumo", f"{_fmt(inputs['daily_kwh'])} kWh/día"), ("Pico", f"{_fmt(inputs['peak_kw'])} kW · {_basis_label(inputs)}")]
        if rg0.get("zone_label"):
            summary.append(("Clima", f"{rg0['zone_label']} ({rg0['years']} años)"))
        return {"rows": rows, "notes": notes, "headline": (notes[0] + (" " + soc_text if soc_text else "")), "warnings": warnings, "details": details, "summary": summary,
                "optimo": {"kwp": band["optimo"]["system_kw"], "battery_kwh": band["optimo"]["battery_nominal_kwh"], "inverter_kw": band["optimo"]["inverter_kw"], "peak_kw": inputs.get("peak_kw") or inputs.get("critical_peak_kw")}}

    # hybrid
    cols = [band["piso"], band["optimo"], band["techo"]]
    rows = [
        {"label": "Paneles (potencia DC)", "unit": "kWp", "values": [_fmt(c["system_kw"]) for c in cols], "key": "kwp"},
        {"label": "Batería (capacidad nominal)", "unit": "kWh", "values": [_fmt(c["battery_nominal_kwh"]) for c in cols], "key": "battery"},
        {"label": "Inversor (potencia AC, en isla)", "unit": "kW", "values": [_fmt(c["inverter_kw"]) for c in cols], "key": "inverter"},
        {"label": "Reducción de kWh que entrega", "unit": "%", "values": [_fmt(c["kwh_reduction_pct_at_size"]) for c in cols]},
    ]
    red_goal = goals.get("reduction_target_pct")
    if red_goal:
        rows[-1] = {**rows[-1], "met": [c["kwh_reduction_pct_at_size"] >= float(red_goal) - 0.5 for c in cols], "goal": [_fmt(float(red_goal), 0)] * 3,
                    "legend": f"✓ entrega la meta de reducción de {_fmt(float(red_goal), 0)} % del consumo."}
    rel = all(c.get("rel_goal") for c in cols)
    gpct = _fmt((cols[2].get("check") or {}).get("growth_pct") or 0, 0)
    if rel:
        for key, tkey, label in (("outage_cover_pct", "outage_target", "Cortes de red que aguanta"), ("nights_ok_pct", "night_target", "Noches que cubre")):
            if cols[1]["rel_goal"].get(tkey) is None:
                continue
            tg = [c["rel_goal"][tkey] for c in cols]
            rows.append({"label": label, "unit": "%", "values": [_fmt(c["rel_goal"][key], 0) for c in cols],
                         "met": [c["rel_goal"][key] is not None and c["rel_goal"][key] >= t - 0.5 for c, t in zip(cols, tg)],
                         "goal": [_fmt(t, 0) for t in tg],
                         "legend": (f"✓ cumple la meta de esa columna: {_fmt(tg[0], 0)} % (Mínimo) · {_fmt(tg[1], 0)} % (Óptimo) · "
                                    f"{_fmt(tg[2], 0)} % con {gpct} % más consumo (Máximo). Con {_yrs()} de clima real y los cortes reales de la flota.")})
    if rel and all(c["rel_goal"].get("full_days_pct") is not None for c in cols):
        rows.append({"label": "Días que la batería se recarga al 100 %", "unit": "%",
                     "values": [_fmt(c["rel_goal"]["full_days_pct"], 0) for c in cols],
                     "met": [c["rel_goal"]["full_days_pct"] >= RECHARGE_FULL_PCT - 0.5 for c in cols],
                     "goal": [_fmt(RECHARGE_FULL_PCT, 0)] * 3,
                     "legend": f"✓ los paneles recargan la batería al 100 % al menos el {_fmt(RECHARGE_FULL_PCT, 0)} % de los días (la red no la carga)."})
    roof_row, roof_notes, roof_warn = _roof_rows_notes(cols, goals, inputs, None)
    if roof_row:
        rows[1:1] = roof_row
    a = band["optimo"]["assumptions"]
    notes = [*roof_notes,
             f"Carga crítica {_fmt(inputs['critical_daily_kwh'])} kWh/día (pico {_fmt(inputs['critical_peak_kw'])} kW"
             + (f", todo conectado a la vez; con factores de demanda {_fmt(inputs['critical_peak_calc_kw'])} kW" if inputs.get("peak_basis") == "connected"
                else f", medido en flota; con factores de demanda {_fmt(inputs['critical_peak_calc_kw'])} kW" if (inputs.get("peak_design") or {}).get("basis") == "fleet" else "")
             + f"); casa completa {_fmt(inputs['whole_home_daily_kwh'])} kWh/día.",
             f"Carga nocturna {_fmt(a['night_load_fraction'] * 100, 0)}% ({'medida' if a['night_load_fraction_source'] == 'measured' else 'por defecto'}) · "
             f"fracción diurna {_fmt(a['daytime_fraction'] * 100, 0)}% · DoD de referencia {_fmt(band['optimo']['assumptions']['reference_battery_dod_pct'], 0)}%.",
             f"Batería definida por: {'respaldo' if band['optimo']['battery_driven_by'] == 'backup' else 'ciclado diario'}. "
             f"Paneles definidos por: {'meta de reducción de kWh' if band['optimo']['pv_driven_by'] == 'kwh_reduction' else 'cobertura FV'}."]
    if not assumptions.get("site_exports_to_grid") and tier.pv_coverage > dt.NON_EXPORTING_COVERAGE_CEILING:
        notes.append(f"Cobertura {_fmt(tier.pv_coverage, 2)}× supera ~{dt.NON_EXPORTING_COVERAGE_CEILING}×: un sitio que no exporta no aprovecharía el excedente.")
    n_roof = len(roof_notes)
    rel_text, rel_warn = "", []
    if rel:
        rg = band["optimo"]["rel_goal"]
        want = " y ".join(t for t in (f"aguantar {_fmt(rg['outage_target'], 0)} % de los cortes de red" if rg["outage_target"] else "",
                                      f"cubrir {_fmt(rg['night_target'], 0)} % de las noches" if rg["night_target"] else "") if t)
        rel_text = (f"Meta del punto óptimo: {want}, con el clima real de {rg['zone_label']} ({rg['years']} años) y los cortes reales de la flota. ")
        if not all(c["rel_goal"]["met"] for c in cols):
            rel_warn.append("Con las baterías de la búsqueda no se llega a la meta de cortes o noches en algún escenario: baja la meta o revisa la reserva de SoC.")
    rel_text += ("Regla de diseño: Mínimo cumple justo las metas (paneles para la reducción pedida y para recargar la batería al 100 % en un día normal, y "
                 + ("la batería más chica que aguanta los cortes pedidos); " if rel else "la batería de las noches de respaldo); ")
                 + "Óptimo " + (f"pide {_fmt(HYBRID_OPTIMO_STEP_PTS, 0)} puntos más y " if rel else "")
                 + f"es al menos 15 % más grande, con paneles y batería creciendo juntos; Máximo es el Óptimo con {gpct} % más consumo.")
    warnings = ([roof_warn] if roof_warn else []) + rel_warn + [n for n in notes if n.startswith("Cobertura ") and "no exporta" in n]
    details = [n for n in notes[n_roof + 1:] if n not in warnings] + list(roof_notes[:1])
    summary = [("Carga crítica", f"{_fmt(inputs['critical_daily_kwh'])} kWh/día"), ("Pico", f"{_fmt(inputs['critical_peak_kw'])} kW · {_basis_label(inputs)}"),
               ("Casa completa", f"{_fmt(inputs['whole_home_daily_kwh'])} kWh/día")]
    return {"rows": rows, "notes": notes, "headline": notes[n_roof] + (" " + rel_text if rel_text else ""), "warnings": warnings, "details": details, "summary": summary,
            "optimo": {"kwp": band["optimo"]["system_kw"], "battery_kwh": band["optimo"]["battery_nominal_kwh"], "inverter_kw": band["optimo"]["inverter_kw"], "peak_kw": inputs.get("peak_kw") or inputs.get("critical_peak_kw")}}


def _simulation_block(system_type: str, inputs: dict, block: dict, ref: dict, goals: dict) -> dict | None:
    """Replay of real fleet weather, load patterns and (hybrids) grid outages against this design. Off-grid asks "how often does the
    energy run out"; hybrid asks "how much does solar+battery cover, how many nights does the battery last, how many real outages
    would it outlast" — the grid is its fallback, so "unserved energy" is not its failure mode.
    Best-effort and never blocks: no cached dataset yet -> {"pending": True}."""
    if system_type not in ("off_grid", "hybrid"):
        return None
    try:
        from calculations import fleet_simulation as fs

        ds = fs.get_dataset()
        if ds is None or (system_type == "hybrid" and "hybrid" not in ds):
            return {"pending": True}
        optimo = block.get("optimo") or {}
        kwp = float(optimo.get("kwp") or 0)
        roof = dt.roof_capacity_kwp(goals.get("roof_area_m2"), goals.get("roof_panel_w"), *dt.roof_geometry(goals))
        roof_capped = bool(roof and kwp > roof + 1e-9)
        if roof_capped:
            kwp = float(roof)                       # the sun can only fill the panels that fit
        if not kwp or not ds.get("k"):
            return {"unavailable": True, "validation": ds.get("validation") or []}
        fleet_battery = ((ref.get("suggestion") or {}).get("battery_nominal_kwh") or {}).get("median")
        compare = {"formula": optimo.get("battery_kwh"), "fleet": fleet_battery}
        if system_type == "hybrid":
            reserve = float(goals.get("reserve_soc_pct") or 30.0)
            res = fs.design_hybrid(ds, float(inputs["critical_daily_kwh"]), kwp, reserve_pct=reserve, compare_batteries=compare)
            if res is None:
                return {"unavailable": True, "validation": ds.get("validation") or []}
            res["kind"], res["roof_capped"] = "hybrid", roof_capped
            res["accepted"] = [v for v in res["validation"] if v["accepted"]]
            return res
        daily = float(inputs["daily_kwh"])
        reserve = float(goals.get("reserve_soc_pct") or 35.0)
        res = fs.design(ds, daily, kwp, reserve_pct=reserve, compare_batteries=compare)
        if res is None:
            return {"unavailable": True, "validation": ds.get("validation") or []}
        dmax = inputs.get("daily_kwh_max")
        if dmax and dmax > daily * 1.05:
            mx = fs.design(ds, float(dmax), kwp * dmax / daily, reserve_pct=reserve)
            res["max_case"] = None if mx is None else {"daily_kwh": float(dmax), "battery_min_physical": mx["battery_min_physical"],
                                                       "battery_min_reserve": mx["battery_min_reserve"]}
        res["kind"], res["roof_capped"] = "off_grid", roof_capped
        res["accepted"] = [v for v in res["validation"] if v["accepted"]]
        return res
    except Exception:
        return None


LEANER_MAX_LOW_SOC_DAYS_PCT = 2.0     # a fleet site "works" when its bank went under 20 % on at most this share of its days
LEANER_MIN_GAP_PCT = 15.0             # ...and the design asks for at least this much more battery (per kWh/day) than it has


def _leaner_sites(sites: list[dict], optimo: dict, daily: float) -> list[dict]:
    """Healthy fleet sites that serve their own load with LESS equipment per kWh/day than the Punto óptimo asks for (fewer panels
    and a smaller battery, both relative to their consumption) and whose bank has stayed out of trouble. They are evidence that the
    design is probably bigger than needed — a hint, never a change to the design. Biggest battery gap first."""
    kwp, batt = float(optimo.get("kwp") or 0), float(optimo.get("battery_kwh") or 0)
    if daily <= 0 or kwp <= 0 or batt <= 0:
        return []
    d_kwp, d_batt = kwp / daily, batt / daily
    out = []
    for x in sites:
        kr, br, low = x.get("kwp_per_kwh_day"), x.get("battery_per_kwh_day"), x.get("low_soc_days_pct")
        if x.get("verdict") != "sano" or not kr or not br or low is None or low > LEANER_MAX_LOW_SOC_DAYS_PCT:
            continue
        gap = 100.0 * (d_batt - br) / d_batt
        if kr <= d_kwp + 1e-9 and gap >= LEANER_MIN_GAP_PCT:
            out.append({"name": x["name"], "load": x["avg_load_kwh"], "kwp": x["kwp"], "battery": x["battery_nominal_kwh"], "low_soc": low,
                        "kwp_at_daily": kr * daily, "battery_at_daily": br * daily, "battery_gap_pct": gap})
    return sorted(out, key=lambda r: -r["battery_gap_pct"])


def _fleet_alerts(ref: dict, optimo: dict, where: dict | None) -> list[str]:
    """One-line comparisons between the Punto óptimo and what healthy fleet sites use, shown only when the gap is large (>= 20 %)."""
    out, sg = [], ref.get("suggestion") if ref.get("comparable") else None
    if sg:
        for key, name, val in (("battery_nominal_kwh", "batería", optimo.get("battery_kwh")), ("kwp", "paneles", optimo.get("kwp"))):
            med = (sg.get(key) or {}).get("median")
            if med and val:
                gap = 100.0 * (med - float(val)) / float(val)
                if abs(gap) >= 20:
                    out.append(f"La flota usa ~{abs(gap):.0f} % {'menos' if gap < 0 else 'más'} {name} para este consumo.")
    if where and (where["above"] or where["below"]):
        out.append(f"Tu consumo queda {'por encima' if where['above'] else 'por debajo'} de todos los sitios medidos: la comparación con la flota es una extrapolación.")
    return out


def _fleet_block(system_type: str, inputs: dict, block: dict | None, goals: dict | None = None) -> dict | None:
    """What REAL monitored sites like this one look like (vrm-monitor fleet), next to the formula's own target. Read-only
    and best-effort: any failure reading the fleet just hides the card."""
    if system_type not in ("off_grid", "hybrid") or not block or inputs.get("missing"):
        return None
    daily = inputs.get("daily_kwh") if system_type == "off_grid" else inputs.get("critical_daily_kwh")
    if not daily or daily <= 0:
        return None
    try:
        from calculations import fleet_reference as fr

        ref = fr.reference_class(fr.load_fleet(), system_type=system_type, daily_kwh=float(daily))
        coverage = fr.fleet_coverage()
    except Exception:
        return None
    sites = sorted(ref["comparable"], key=lambda x: x["avg_load_kwh"])
    sim = _simulation_block(system_type, inputs, block, ref, goals or {})
    try:
        from calculations.fleet_peaks import peak_for_consumption

        peak = peak_for_consumption(float(daily))
    except Exception:                                   # noqa: BLE001 — informational
        peak = None
    calc_peak = inputs.get("critical_peak_calc_kw") if system_type == "hybrid" else (inputs.get("peak_calc_kw") or inputs.get("peak_kw"))
    loads = sorted(x["avg_load_kwh"] for x in sites)
    where = None
    if len(loads) >= 3:         # where the design's daily consumption falls among the real sites of this type (informational)
        pct = 100.0 * sum(1 for v in loads if v <= float(daily)) / len(loads)
        where = {"pct": pct, "n": len(loads), "median": loads[len(loads) // 2] if len(loads) % 2 else (loads[len(loads) // 2 - 1] + loads[len(loads) // 2]) / 2,
                 "min": loads[0], "max": loads[-1], "above": float(daily) > loads[-1], "below": float(daily) < loads[0]}
    leaner = _leaner_sites(sites, block.get("optimo") or {}, float(daily))
    return {"alerts": _fleet_alerts(ref, block.get("optimo") or {}, where), "ref": ref, "sim": sim, "coverage": coverage, "daily_kwh": daily, "formula": block.get("optimo"), "where": where, "leaner": leaner,
            "peak": peak, "calc_peak_kw": calc_peak,
            "roof_kwp": dt.roof_capacity_kwp((goals or {}).get("roof_area_m2"), (goals or {}).get("roof_panel_w"), *dt.roof_geometry(goals)),
            "sites": [{"name": x["name"], "load": x["avg_load_kwh"], "kwp": x["kwp"], "battery": x["battery_nominal_kwh"], "inverter": x["inverter_kw"],
                       "peak_kw": (x["peak_max_w"] / 1000.0) if x["peak_max_w"] else None,
                       "low_soc": x["low_soc_days_pct"], "cycles": x["cycles_per_day"], "verdict": x["verdict"],
                       "anomalies": ", ".join(x["anomaly_types"])} for x in sites]}


# ── current state, context ───────────────────────────────────────────────


def _current(blob: dict, system_type: str, daytime_fraction: float) -> dict:
    """The goals/assumptions/preset the page should show: the stored ones if they were written for this system type,
    otherwise the pre-fill defaults."""
    stored = blob.get("objectives") or {}
    if stored.get("system_type") == system_type and stored.get("goals"):
        defaults = _default_goals(system_type, daytime_fraction)
        goals = {**defaults, **stored["goals"]}
        if system_type == "off_grid" and "max_fail_days_year" not in stored["goals"]:
            goals["max_fail_days_year"] = None              # goals saved before this one existed keep the sizing they were confirmed with
        if system_type == "hybrid":
            for _k in ("outage_cover_pct", "night_cover_pct"):
                if _k not in stored["goals"]:
                    goals[_k] = None                        # same for hybrid drafts saved before these goals existed
        assumptions = {**_default_assumptions(system_type), **(stored.get("assumptions") or {})}
        if system_type in ("hybrid", "off_grid") and "peak_basis" not in (stored.get("assumptions") or {}):
            assumptions["peak_basis"] = "calculated"        # a draft saved before the option existed keeps the peak it was sized with
        return {"goals": goals, "assumptions": assumptions, "preset": stored.get("preset") or _match_preset(system_type, goals),
                "confirmed": bool(stored.get("confirmed")), "ack_ceiling_pct": stored.get("ack_ceiling_pct"),
                "source": stored.get("source", "user"), "stored": True}
    return {"goals": _default_goals(system_type, daytime_fraction), "assumptions": _default_assumptions(system_type),
            "preset": "sugerido" if system_type == "grid_zero" else _default_preset(system_type), "confirmed": False,
            "ack_ceiling_pct": None, "source": "default", "stored": False}


def _daytime_fraction(blob: dict, system_type: str, vid: str | None) -> tuple[float, str]:
    if system_type == "grid_zero":
        d = _daytime(blob, vid)
        return float(d["fraction"]), d.get("note", "")
    return _hybrid_daytime(), ""


def _days_goal_text(goals: dict) -> str:
    if worst_year_goal(goals) <= 0:
        return "ningún día sin cubrir, ni en el peor año,"
    return f"≤ {_fmt(float(goals['max_fail_days_year']))} días/año sin cubrir"


def _yrs() -> str:
    """"5 años": how many years of real weather back the reliability goals (grows as the climate history is updated)."""
    from calculations import climate_history

    return climate_history.years_text()


def build_context(blob: dict, vid: str | None = None) -> dict:
    blob = blob or {}
    system_type = _system_type(blob)
    fraction, day_note = _daytime_fraction(blob, system_type, vid)
    cur = _current(blob, system_type, fraction)
    goals, assumptions = cur["goals"], cur["assumptions"]
    status = _status(system_type, goals, assumptions, fraction, blob)
    inputs = _inputs(blob, system_type, assumptions.get("peak_basis") or "calculated")
    block = _block(system_type, goals, assumptions, inputs, fraction) if not status["errors"] else None

    ack_ok = (not status["needs_ack"]) or cur["ack_ceiling_pct"] == status["ceiling_pct"]
    field_errors = {e.split(":", 1)[0]: e.split(":", 1)[1].strip() for e in status["errors"] if ":" in e}
    fields = [
        {**spec, "help": (spec.get("help") or "").replace("{años}", _yrs()), "value": goals.get(spec["name"]), "error": field_errors.get(spec["name"]),
         "min": _range(system_type, spec["name"])[0], "max": _range(system_type, spec["name"])[1]}
        for spec in FIELD_SPECS[system_type]
        if spec["name"] not in _FLEET_GOAL_NAMES or goals.get(spec["name"]) is not None
    ]
    fields.sort(key=lambda f: 0 if f["name"] in _FLEET_GOAL_NAMES else 1)
    return {
        "system_type": system_type,
        "fields": fields,
        "presets": ([{"key": k, "label": _preset_label(k), "active": cur["preset"] == k} for k in _preset_keys(system_type)]
                    if system_type != "grid_zero" else []),
        "preset": cur["preset"],
        "fleet_toggle": system_type in _FLEET_GOAL,
        "uses_fleet": _uses_fleet(system_type, goals),
        "assumptions": assumptions,
        "night_load_pct": None if assumptions.get("night_load_fraction") is None else round(assumptions["night_load_fraction"] * 100, 1),
        "block": block,
        "fleet": _fleet_block(system_type, inputs, block, goals),
        "inputs_missing": inputs["missing"],
        "errors": status["errors"],
        "needs_ack": status["needs_ack"],
        "ack_checked": status["needs_ack"] and ack_ok,
        "ceiling_pct": status["ceiling_pct"],
        "daytime_note": day_note,
        "daytime_fraction_pct": round(fraction * 100),
        "confirmed": cur["confirmed"],
        "from_default": cur["source"] == "default" and not cur["stored"],
        "can_continue": not status["errors"] and (not status["needs_ack"] or ack_ok),
    }


# ── actions ──────────────────────────────────────────────────────────────


def recalc(blob: dict, form, vid: str | None = None) -> dict:
    """`paso/6/recalcular` and Atrás: re-parse what is on screen into an `objectives` dict. Never confirms — it keeps
    `confirmed` only when nothing about the goals changed, so editing a confirmed goal blocks Equipos again until it
    is re-confirmed (plan §1.8)."""
    system_type = _system_type(blob)
    fraction, _ = _daytime_fraction(blob, system_type, vid)
    cur = _current(blob, system_type, fraction)

    preset = (form.get("apply_preset") or "").strip()
    fleet = (form.get("apply_fleet") or "").strip()
    if system_type in _FLEET_GOAL and fleet in ("on", "off"):
        goals = {**cur["goals"], **_fleet_toggle_goals(system_type, fleet == "on")}
        assumptions = cur["assumptions"]
        preset_name = _match_preset(system_type, goals)
    elif system_type != "grid_zero" and preset in _preset_keys(system_type):
        goals = {**cur["goals"], **_preset_goals(system_type, preset)}
        assumptions = cur["assumptions"]
        preset_name = preset
    elif form.get("apply_preset") == "sugerido" and system_type == "grid_zero":
        goals, assumptions, preset_name = _default_goals(system_type, fraction), cur["assumptions"], "sugerido"
    else:
        goals, assumptions = parse_form(system_type, form, cur["goals"], cur["assumptions"])
        preset_name = _match_preset(system_type, goals)

    status = _status(system_type, goals, assumptions, fraction, blob)
    unchanged = bool(cur["stored"] and goals == cur["goals"] and assumptions == cur["assumptions"])
    ack_posted = bool(status["needs_ack"] and form.get("ack_unattainable") == "on")
    # Confirmation survives only an edit that changed nothing, and only while any above-ceiling goal is still
    # acknowledged — unticking the box or touching a goal sends the draft back to unconfirmed.
    confirmed = bool(cur["confirmed"] and unchanged and (not status["needs_ack"] or ack_posted))
    return {"system_type": system_type, "preset": preset_name, "goals": goals, "assumptions": assumptions,
            "confirmed": confirmed, "ack_ceiling_pct": status["ceiling_pct"] if ack_posted else None, "source": "user"}


def save_step(blob: dict, form, vid: str | None = None) -> tuple[dict, list[str]]:
    """Siguiente: (objectives, errors). Confirms only when every goal is valid and any above-ceiling goal has been
    explicitly acknowledged; otherwise the edits are kept unconfirmed and `errors` says why."""
    objectives = recalc(blob, form, vid)
    system_type = objectives["system_type"]
    fraction, _ = _daytime_fraction(blob, system_type, vid)
    status = _status(system_type, objectives["goals"], objectives["assumptions"], fraction, blob)
    errors = list(status["errors"])
    # A browser always submits every goal field (blank ones as ""), so a POST that lacks one is not the form —
    # recalc() would silently fall back to the pre-filled defaults and "confirm" goals nobody looked at.
    absent = [spec["name"] for spec in FIELD_SPECS[system_type] if not spec.get("optional") and f"g_{spec['name']}" not in form]
    if absent:
        errors.append("form: Faltan campos de objetivos (" + ", ".join(absent) + ").")
    if status["needs_ack"] and form.get("ack_unattainable") != "on":
        errors.append("ack: La meta de reducción supera lo alcanzable sin baterías — marca la casilla para confirmarla de todos modos.")
    if errors:
        return {**objectives, "confirmed": False}, errors
    ack = status["ceiling_pct"] if status["needs_ack"] else None
    return {**objectives, "confirmed": True, "ack_ceiling_pct": ack, "source": "user"}, []


def mirror_consumption(objectives: dict) -> dict:
    """What Step 6 Equipos (unchanged) still reads from `consumption`: confirming Objetivos writes the autonomy goal
    there so Objetivos stays the only place it is entered."""
    goals = objectives.get("goals") or {}
    if objectives.get("system_type") == "off_grid" and goals.get("autonomy_days") is not None:
        return {"autonomy_days": float(goals["autonomy_days"])}
    if objectives.get("system_type") == "hybrid" and goals.get("backup_nights") is not None:
        return {"autonomy_days": float(goals["backup_nights"])}
    return {}


def is_ready(blob: dict) -> bool:
    """The gate for Equipos and everything after (plan §1.8): goals confirmed for THIS system type, or a draft that
    was already at/past Equipos before objectives existed (grandfathered — it has no `objectives` at all)."""
    blob = blob or {}
    stored = blob.get("objectives")
    if stored:
        return bool(stored.get("confirmed")) and stored.get("system_type") == _system_type(blob)
    return draft.effective_step_reached(blob.get("meta")) >= GRANDFATHER_FROM_STEP


def sweet_spot(blob: dict) -> dict | None:
    """The numeric sweet-spot band for the draft's effective goals (confirmed, or the defaults for a grandfathered
    draft), or None when the goals are invalid or an earlier step's data is missing. Never calls the AI — Grid Zero
    uses the cached daytime fraction. Used by the goals-vs-design check at Equipos."""
    blob = blob or {}
    system_type = _system_type(blob)
    eff = effective_goals(blob)
    fraction = eff["daytime_fraction"]
    if _status(system_type, eff["goals"], eff["assumptions"], fraction, blob)["errors"]:
        return None
    inputs = _inputs(blob, system_type, eff["assumptions"].get("peak_basis") or "calculated")
    if inputs["missing"]:
        return None
    band, goal_obj = _raw_band(system_type, eff["goals"], eff["assumptions"], inputs, fraction)
    stored = blob.get("objectives") or {}
    ack = bool(stored.get("ack_ceiling_pct"))
    return {"system_type": system_type, "goals": eff["goals"], "assumptions": eff["assumptions"], "goal_obj": goal_obj,
            "inputs": inputs, "band": band, "daytime_fraction": fraction, "source": eff["source"], "ack": ack}


def _cached_fraction(blob: dict, system_type: str) -> float:
    """Grid Zero daytime fraction WITHOUT an AI call: the one Objetivos cached, else the one Equipos' own MPPT step
    estimated (so a draft that never visited Objetivos is still judged against the fraction the page itself uses),
    else the 0.45 default Step 6 falls back to."""
    if system_type == "grid_zero":
        scratch = blob.get("scratch") or {}
        for fraction in (((scratch.get("obj") or {}).get("daytime") or {}).get("fraction"),
                         ((scratch.get("s6") or {}).get("coverage_ai") or {}).get("fraction")):
            if fraction:
                return float(fraction)
        return 0.45
    return dt.HYBRID_ASSUMPTION_DEFAULTS["daytime_fraction"]


def effective_goals(blob: dict) -> dict:
    """What the goals-vs-design check (a later step) judges against: the confirmed goals, or the defaults — tagged
    `source: "default"` — for a grandfathered draft. Never calls the AI (uses the cached daytime fraction)."""
    system_type = _system_type(blob)
    fraction = _cached_fraction(blob, system_type)
    cur = _current(blob, system_type, fraction)
    return {"system_type": system_type, "goals": cur["goals"], "assumptions": cur["assumptions"],
            "source": "default" if not cur["stored"] else cur["source"], "confirmed": cur["confirmed"],
            "daytime_fraction": fraction}
