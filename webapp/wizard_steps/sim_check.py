"""Real-data verdict at Equipos: the equipment the engineer chose, replayed against the fleet's real sun, load patterns (and, for
hybrids, real grid outages). Thin glue over `calculations/fleet_simulation.py`; informational only — it never blocks Equipos.
Off-Grid / Hybrid only. Best-effort: any failure hides the card, and a missing cache shows "preparing" (never blocks the page)."""
from __future__ import annotations

from webapp.wizard_steps import s6_objetivos


def build(blob: dict, facts: dict) -> dict | None:
    """`facts`: system_kw (installed array, kWp), battery_installed_kwh and optional `tier` ("piso" / "optimo" / "techo", default
    "optimo"): the share of the fleet's load patterns the design must serve (fleet_simulation.TIER_SHARE_PCT). None when there is
    nothing to test."""
    try:
        from calculations import fleet_simulation as fs

        sp = s6_objetivos.sweet_spot(blob)
        if sp is None or sp["system_type"] not in ("off_grid", "hybrid"):
            return None
        kwp, batt = float(facts.get("system_kw") or 0), float(facts.get("battery_installed_kwh") or 0)
        if kwp <= 0 or batt <= 0:
            return None
        ds = fs.get_dataset()
        hybrid = sp["system_type"] == "hybrid"
        if ds is None or (hybrid and "hybrid" not in ds):
            return {"pending": True, "kind": sp["system_type"]}
        if not ds.get("k"):
            return None
        inputs = sp["inputs"]
        daily = float(inputs["critical_daily_kwh"] if hybrid else inputs["daily_kwh"])
        reserve = float(sp["goals"].get("reserve_soc_pct") or (30.0 if hybrid else 35.0))
        compare = {"installed": batt}
        site = blob.get("site") or {}
        growth_pct = None
        if hybrid:
            out_goal, night_goal = sp["goals"].get("outage_cover_pct"), sp["goals"].get("night_cover_pct")
            zone = fs.nearest_zone(ds, site.get("lat"), site.get("lon")) if (out_goal or night_goal) else None
            # Same columns as Objetivos (s6_objetivos._apply_hybrid_reliability): Mínimo the goal, Óptimo the goal + 5 points, Máximo
            # that with the "crecimiento futuro" load.
            tier = facts.get("tier") or "optimo"
            step = 0.0 if tier == "piso" else s6_objetivos.HYBRID_OPTIMO_STEP_PTS
            out_goal = min(99.0, float(out_goal) + step) if out_goal else out_goal
            night_goal = min(99.0, float(night_goal) + step) if night_goal else night_goal
            if tier == "techo":
                growth = s6_objetivos._growth_factor(sp["goals"], inputs)
                daily, growth_pct = daily * growth, (growth - 1.0) * 100.0
            res = fs.design_hybrid(ds, daily, kwp, reserve_pct=reserve, compare_batteries=compare, zone=zone)
        else:
            res = fs.design(ds, daily, kwp, reserve_pct=reserve, compare_batteries=compare)
        if res is None:
            return None
        c = res["compare"][0]
        out = {"kind": sp["system_type"], "kwp": kwp, "battery": batt, "daily_kwh": daily, "reserve_pct": res["reserve_pct"],
               "scenarios": res["scenarios"], "days": res["days"], "window": res["window"]}
        if hybrid:
            night_t = float(night_goal) if night_goal else fs.NIGHT_TARGET_PCT
            out_t = float(out_goal) if out_goal else fs.OUTAGE_TARGET_PCT
            # With Objetivos goals set, only the goals asked for are judged (a Mínimo sized for outages is not failed on nights).
            judge_night, judge_out = (bool(night_goal), bool(out_goal)) if (out_goal or night_goal) else (True, True)
            night_ok = not judge_night or c["nights_ok_pct"] >= night_t - 0.5
            out_ok = not judge_out or c["outage_cover_pct"] is None or c["outage_cover_pct"] >= out_t - 0.5
            fails = [t for t, ok in (("la noche", night_ok), ("los cortes de red", out_ok)) if not ok]
            out.update(ok=not fails, fails=fails, nights_ok_pct=c["nights_ok_pct"], night_target=night_t, judge_night=judge_night,
                       outage_cover_pct=c["outage_cover_pct"], outage_target=out_t,
                       zone_label=res.get("zone_label") if zone else None, years=res.get("years") if zone else None,
                       import_pct=c["import_pct"], import_pct_adj=c["import_pct_adj"],
                       battery_min_nights=res["battery_min_nights"], battery_min_backup=res["battery_min_backup"],
                       backup_median_h=c["backup_median_h"], backup_p10_h=c["backup_p10_h"], outages_enough=res["outages"]["enough"],
                       growth_pct=growth_pct)
        else:
            days_ok, streak_ok = c["fail_pct_physical"] <= fs.TARGET_FAIL_PCT, c["streak_p90"] <= fs.TARGET_STREAK_DAYS
            fails = [t for t, ok in (("los días con apagón", days_ok), ("el apagón más largo", streak_ok)) if not ok]
            zev = None
            goal_days = sp["goals"].get("max_fail_days_year")
            if goal_days:                               # the zone's 5 real years replace the fleet window as the verdict
                zone = fs.nearest_zone(ds, (blob.get("site") or {}).get("lat"), (blob.get("site") or {}).get("lon"))
                # Mínimo: half of the fleet's load patterns; Óptimo: 3 in 4; Máximo: the Óptimo rule with the "crecimiento futuro" load
                # (s6_objetivos._apply_reliability, Oscar 2026-12-08).
                tier = facts.get("tier") or "optimo"
                share = fs.TIER_SHARE_PCT["piso" if tier == "piso" else "optimo"]
                growth = s6_objetivos._growth_factor(sp["goals"], inputs) if tier == "techo" else 1.0
                zev = fs.evaluate_zone(ds, zone, daily * growth, kwp, batt, share_pct=share, goal_days=float(goal_days), goal_worst=0.0) if zone else None
                if zev:
                    zev = {**zev, "growth_pct": (growth - 1.0) * 100.0}
            if zev:
                days_ok = (zev["served_pct"] or 0.0) >= zev["share_pct"] - 1e-9
                fails = [] if days_ok else ["los días al año sin cubrir"]
                c = {**c, "soc_typ_pct": zev["soc_typ_pct"]}
                out.update(days_year=zev["days_year"], days_year_worst=zev["days_year_worst"], days_target=float(goal_days),
                           served_pct=zev["served_pct"], share_pct=zev["share_pct"], patterns=zev["patterns"], growth_pct=zev["growth_pct"],
                           zone_label=zev["zone_label"], years=zev["years"])
            out.update(ok=not fails, fails=fails, fail_pct=c["fail_pct_physical"], fail_target=fs.TARGET_FAIL_PCT,
                       reserve_days_pct=c["fail_pct_reserve"], streak=c["streak_p90"], soc_typ_pct=c.get("soc_typ_pct"),
                       soc_typ_target=sp["goals"].get("typical_min_soc_pct"), streak_target=fs.TARGET_STREAK_DAYS,
                       battery_min=res["battery_min_physical"], battery_min_reserve=res["battery_min_reserve"], kwp_min=res.get("kwp_min"))
        return out
    except Exception:                                   # noqa: BLE001 — informational card, never break Equipos
        return None


_BILL_CACHE: dict = {}


def tou_rates(blob: dict) -> dict | None:
    """{period: {"energy", "demand"}} when the draft's tariff is time-of-use (T-MT...) and the service is three-phase, else None."""
    try:
        from calculations import industrial_profiles as ip
        from calculations import tariff_tou
        from database.tariffs_db import get_tariff_periods

        tid = (blob.get("utility") or {}).get("tariff_type_id")
        if not tid or not ip.is_three_phase(blob):
            return None
        return tariff_tou.rates_from_rows(get_tariff_periods(tid))
    except Exception:                                   # noqa: BLE001
        return None


def grid_zero_bills(blob: dict, kwp: float, inverter_kw: float, rates: dict) -> dict | None:
    """The average monthly bill (₡) of the plant without and with the zero-export array, energy AND demand by period, replayed hour by hour
    against the zone's 5 real years of sun. {"bill_before", "bill_after", "demand_before", "demand_after", "kw_before", "kw_after"} or None."""
    try:
        import numpy as np
        import pandas as pd

        from calculations import fleet_simulation as fs
        from calculations import industrial_profiles as ip
        from calculations import tariff_tou

        ds = ip.dataset_for_blob(fs.get_dataset(), blob)
        site = blob.get("site") or {}
        avg = float((blob.get("consumption") or {}).get("avg_kwh") or 0)
        if not ds or not ds.get("k") or kwp <= 0 or avg <= 0 or not ds.get("industrial_site"):
            return None
        zone = fs.nearest_zone(ds, site.get("lat"), site.get("lon"))
        sc = fs._scenarios(ds, zone) if zone else None
        if not sc or sc.get("zone") != zone:
            return None
        key = (id(ds), zone, round(kwp, 2), round(inverter_kw, 2), round(avg), tuple(sorted((p, r["energy"], r["demand"]) for p, r in rates.items())))
        if key in _BILL_CACHE:
            return _BILL_CACHE[key]
        ratio = max(1.0, kwp / inverter_kw) if inverter_kw > 0 else 1.2
        local = pd.DatetimeIndex(sc["index"] + pd.Timedelta(hours=fs.LOCAL_UTC_OFFSET_H))
        uplift = tariff_tou.peak_uplift(ds["industrial_site"])
        daily = avg / 30.4
        before, after = [], []
        for s in range(sc["unit"].shape[0]):
            load = sc["unit"][s] * daily
            pv = ds["k"] * kwp * sc["ghi"][s]
            used = np.minimum(np.minimum(pv, kwp / ratio), load)
            counted = np.repeat(sc["counted"][s], 24)
            before.append(tariff_tou.monthly_bills(local, load, counted, rates, uplift))
            after.append(tariff_tou.monthly_bills(local, load - used, counted, rates, uplift))
        mean = lambda rows, k: float(np.mean([r[k] for r in rows]))              # noqa: E731
        out = {"bill_before": mean(before, "total"), "bill_after": mean(after, "total"),
               "demand_before": mean(before, "demand"), "demand_after": mean(after, "demand"),
               "kw_before": before[0]["kw"], "kw_after": after[0]["kw"]}
        if len(_BILL_CACHE) > 200:
            _BILL_CACHE.clear()
        _BILL_CACHE[key] = out
        return out
    except Exception:                                   # noqa: BLE001 — informational, never break Equipos
        return None


def grid_zero_real(blob: dict, kwp: float, inverter_kw: float) -> dict | None:
    """Grid Zero: what the chosen array really avoids buying — the site's load replayed hour by hour against 5 years of the nearest zone's
    sun with zero export and the real DC/AC ratio (`fleet_simulation.grid_zero_reduction`). None when the history, the consumption or the
    coordinates are missing (the caller keeps the monthly-average projection)."""
    try:
        from calculations import fleet_simulation as fs

        from calculations import industrial_profiles as ip

        ds = ip.dataset_for_blob(fs.get_dataset(), blob)       # three-phase service: the measured plant's load pattern
        site = blob.get("site") or {}
        avg = float((blob.get("consumption") or {}).get("avg_kwh") or 0)
        if not ds or not ds.get("k") or kwp <= 0 or avg <= 0:
            return None
        zone = fs.nearest_zone(ds, site.get("lat"), site.get("lon"))
        if not zone:
            return None
        ratio = max(1.0, kwp / inverter_kw) if inverter_kw > 0 else 1.2
        out = fs.grid_zero_reduction(ds, zone, avg / 30.4, kwp, ratio)
        rates = tou_rates(blob)
        if out and rates:                               # time-of-use tariff: the bill comes from the hourly replay (energy + demand)
            out = {**out, **(grid_zero_bills(blob, kwp, inverter_kw, rates) or {})}
        return out
    except Exception:                                   # noqa: BLE001 — informational, never break Equipos
        return None
