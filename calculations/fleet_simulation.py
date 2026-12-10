"""Design an off-grid battery by replaying REAL conditions: real sunlight and real daily load patterns from the monitored fleet.

The formula in `design_targets` says what a battery should be in theory; this module says what actually happens to a battery of a
given size when it lives through the weather the fleet lived through and loads shaped like the fleet's loads.

How it works
  1. Data (vrm-monitor tables, read-only): 15-minute samples per site (`vrm.site_samples`) and hourly weather per location
     (`vrm.weather_hourly`). Only sites with kWp, battery and system type registered are used (same rule as `fleet_reference`).
  2. Solar response `k` (kW per kWp per kW/m2 of sunlight) is calibrated on off-grid sites where a replay of the site with its own
     panels and battery reproduces its real battery level (correlation >= MIN_CORR, RMSE <= MAX_RMSE_PCT). No such sites -> no
     simulation (we never fall back to a guessed `k`).
  3. A scenario = one weather location x one site's hourly load pattern, scaled so its mean day equals the requested kWh/day.
  4. Each scenario is run hour by hour (battery balance with round-trip and inverter efficiency); a local day "fails" when any
     energy is left unserved. Reported: % of failing days and the longest run of failing days.

Hybrid systems (`design_hybrid`) use the same engine with the grid as the fallback: the battery serves the load down to the
reserve and the grid covers the rest, so the questions are different: how much of the load solar+battery covers, how many nights
the battery lasts until sunrise, and how many REAL grid outages (`vrm.grid_events`) it would have outlasted. A hybrid replay
under-states grid import (real sites import more than an ideal dispatch), so the gap measured on cycling hybrids is reported next to it.

Limits (stated in the UI): daily-scale weather is the fleet's own window (~90 days, rainy season); the load SHAPE comes from other
customers; the model is hourly, so very short peaks are not seen.

The hourly dataset is built from ~100k database rows, so it is cached on disk (`.cache/fleet_sim.pkl`) and rebuilt in the background
when older than STALE_HOURS; `get_dataset()` never blocks a page on a rebuild.
"""
from __future__ import annotations

import logging
import pickle
import threading
import time
from pathlib import Path

import numpy as np
import pandas as pd

log = logging.getLogger(__name__)

CACHE_PATH = Path(__file__).resolve().parent.parent / ".cache" / "fleet_sim.pkl"
STALE_HOURS = 24
DATASET_VERSION = 3              # bump when the cached dataset gains fields; older caches are rebuilt in the background
LOCAL_UTC_OFFSET_H = -6          # Costa Rica / the fleet's region (no daylight saving)
SHIFT_MIN = 60                   # site bucket start -> hour-ending label, matches Open-Meteo's "average of the preceding hour"
ETA_CHARGE = ETA_DISCHARGE = 0.98    # ~sqrt of the 0.96 round-trip default used by design_targets (0.9798)
ETA_INVERTER = 0.96
PHYSICAL_FLOOR_PCT = 10.0        # lowest level the fleet's off-grid banks really reach
TARGET_FAIL_PCT = 2.0            # at most this share of days with unserved energy
TARGET_STREAK_DAYS = 2           # and the 90th-percentile longest run of such days at most this
FAIL_KWH = 0.05                  # a day counts as failing above this much unserved energy
FULL_LEVEL = 0.995               # a day counts as "recharged to 100 %" when the bank reaches this share of its nominal capacity
WARMUP_DAYS = 2
MIN_OVERLAP_DAYS = 20
MIN_CORR, MAX_RMSE_PCT = 0.65, 10.0
MIN_CALIBRATION_SITES = 2
NIGHT_TARGET_PCT = 90.0          # hybrid: the battery should carry the whole night (18:00-06:00) on at least this share of nights
OUTAGE_TARGET_PCT = 90.0         # hybrid: ...and outlast at least this share of real grid outages
NIGHT_START_H, NIGHT_END_H = 18, 6
OUTAGE_MIN_MIN, OUTAGE_MAX_H = 15, 72   # outages shorter than 15 min are noise; longer than 3 days no battery is designed for
MIN_OUTAGES = 8
HYBRID_MIN_CORR = 0.65
# Off-Grid tiers (Oscar, 2026-12-07): each fleet load pattern is a "home" the design is tried against. A tier is the share of those
# homes a design must serve (at the goal's days a year), so an irregular pattern (a vacation cabin, an office) sits at the far end of
# the distribution and only weighs on "Máxima autonomía" instead of pulling every design up through an average. The patterns are not
# labelled by type: where each falls is decided per call, by how hard it is to serve at this consumption.
TIER_SHARE_PCT = {"piso": 50.0, "optimo": 75.0, "techo": 90.0}

_lock = threading.Lock()
_state: dict = {"ds": None, "loaded_at": 0.0, "building": False}


# ── dataset (database → hourly series), cached ───────────────────────────

def _fetch_samples(vrm, site_id: str, page: int = 1000) -> list[dict]:
    rows, start = [], 0
    while True:
        chunk = (vrm.table("site_samples").select("ts,pv_w,load_w,battery_w,soc_pct,grid_w")
                 .eq("site_id", site_id).order("ts").range(start, start + page - 1).execute().data or [])
        rows.extend(chunk)
        if len(chunk) < page:
            return rows
        start += page


def _hourly(df: pd.DataFrame) -> pd.DataFrame:
    x = df[[c for c in ("pv_w", "load_w", "soc_pct", "grid_w") if c in df.columns]].copy()
    x.index = x.index + pd.Timedelta(minutes=SHIFT_MIN)
    return x.resample("1h").mean()


def _replay_soc(pv_kwh, load_kwh, nominal, soc0_pct, floor_pct):
    """One site, one battery, hourly — returns the simulated state of charge (%) per hour."""
    soc = np.empty(len(pv_kwh))
    e, lo = nominal * soc0_pct / 100.0, nominal * floor_pct / 100.0
    for i in range(len(pv_kwh)):
        net = pv_kwh[i] - load_kwh[i] / ETA_INVERTER
        if net >= 0:
            e = min(nominal, e + net * ETA_CHARGE)
        else:
            e -= min(-net / ETA_DISCHARGE, max(0.0, e - lo))
        soc[i] = 100.0 * e / nominal
    return soc


def _load_climate() -> dict:
    """Multi-year hourly sunlight per reference climate zone (`public.climate_ghi_history`, filled by scripts/fetch_climate_history.py):
    {zone: {"label", "lat", "lon", "ghi": hourly W/m2 Series on a UTC index}}. Empty when the table is missing or empty."""
    try:
        from database.supabase_client import get_client

        rows = get_client().table("climate_ghi_history").select("zone,label,lat,lon,year,ghi_wm2").order("year").execute().data or []
    except Exception:                                       # noqa: BLE001 — the fleet window alone still works
        log.warning("fleet_simulation: could not read climate_ghi_history", exc_info=True)
        return {}
    out: dict = {}
    for r in rows:
        z = out.setdefault(r["zone"], {"label": r["label"], "lat": float(r["lat"]), "lon": float(r["lon"]), "parts": []})
        start = pd.Timestamp(year=int(r["year"]), month=1, day=1, tz="UTC")
        z["parts"].append(pd.Series(np.asarray(r["ghi_wm2"], dtype=float), index=pd.date_range(start, periods=len(r["ghi_wm2"]), freq="1h")))
    for z in out.values():
        z["ghi"] = pd.concat(z.pop("parts")).sort_index()
    return out


def nearest_zone(ds: dict, lat, lon) -> str | None:
    """Key of the reference climate zone closest to a site (None without coordinates or without climate history)."""
    clim = (ds or {}).get("climate") or {}
    if not clim or lat is None or lon is None:
        return None
    try:
        la, lo = float(lat), float(lon)
    except (TypeError, ValueError):
        return None
    return min(clim, key=lambda z: (clim[z]["lat"] - la) ** 2 + ((clim[z]["lon"] - lo) * 0.985) ** 2)


def build_dataset() -> dict:
    """Pull the 15-minute samples and weather, reduce to hourly, calibrate and validate the solar response."""
    from database.supabase_client import get_client

    vrm = get_client().schema("vrm")
    sites = vrm.table("sites").select("site_id,display_name,system_type,pv_kwp,battery_nominal_kwh,latitude,longitude").execute().data or []
    hybrid_ids = {s["site_id"] for s in sites if s.get("system_type") == "hybrid"}
    sites = [s for s in sites if s.get("pv_kwp") and s.get("battery_nominal_kwh") and s.get("system_type")]

    wrows, start = [], 0
    while True:
        chunk = (vrm.table("weather_hourly").select("lat,lon,ts,ghi_wm2").order("ts").range(start, start + 999).execute().data or [])
        wrows.extend(chunk)
        if len(chunk) < 1000:
            break
        start += 1000
    w = pd.DataFrame(wrows)
    w["ts"] = pd.to_datetime(w["ts"], utc=True)
    w["lat2"], w["lon2"] = w["lat"].astype(float).round(2), w["lon"].astype(float).round(2)
    weather = {}
    for (la, lo), g in w.groupby(["lat2", "lon2"]):
        s = g.set_index("ts")["ghi_wm2"].sort_index()
        weather[(float(la), float(lo))] = s[~s.index.duplicated()].dropna()

    loads, validation, seen, hybrids = {}, [], set(), []
    for s in sites:
        rows = _fetch_samples(vrm, s["site_id"])
        if not rows:
            continue
        df = pd.DataFrame(rows)
        df["ts"] = pd.to_datetime(df["ts"], utc=True)
        df = df.set_index("ts").sort_index()
        key = (s["display_name"], len(df), float(s["pv_kwp"]))
        if key in seen:                       # the fleet lists some installations twice
            continue
        seen.add(key)
        h = _hourly(df)
        load = (h["load_w"].dropna() / 1000.0)
        if len(load) >= 24 * MIN_OVERLAP_DAYS and load.sum() / (len(load) / 24.0) >= 1.0:
            loads[s["display_name"]] = load
        if s.get("latitude") is None:
            continue
        ghi = weather.get((round(float(s["latitude"]), 2), round(float(s["longitude"]), 2)))
        if ghi is None:
            continue
        if s["system_type"] == "off_grid":
            validation.append(_validate_site(s, h, ghi))
        elif s["system_type"] == "hybrid" and "grid_w" in h:
            hybrids.append((s, h, ghi))

    ok = [v for v in validation if v["accepted"]]
    k = float(np.median([v["k"] for v in ok])) if len(ok) >= MIN_CALIBRATION_SITES else None
    hyb_val = [_validate_hybrid(s, h, g, k) for s, h, g in hybrids] if k else []
    good = [v for v in hyb_val if v["accepted"]]
    gaps = sorted(v["gap_pts"] for v in good)
    hybrid = {"validation": hyb_val, "accepted": len(good),
              "gap_pts": float(np.median(gaps)) if gaps else None,
              "gap_range": (float(np.percentile(gaps, 25)), float(np.percentile(gaps, 75))) if gaps else None,
              "k_sites": [v["k_site"] for v in hyb_val if v["k_site"]], "outages": _fetch_outages(vrm, hybrid_ids)}
    return {"version": DATASET_VERSION, "built_at": time.time(), "weather": weather, "loads": loads, "k": k, "validation": validation,
            "hybrid": hybrid, "climate": _load_climate(),
            "window": (min(s.index[0] for s in weather.values()), max(s.index[-1] for s in weather.values()))}


def _fetch_outages(vrm, site_ids: set) -> dict:
    """Real grid outages at the fleet's hybrid sites, in hours. Outages beyond OUTAGE_MAX_H are counted apart (not designed for)."""
    rows, start = [], 0
    while True:
        chunk = vrm.table("grid_events").select("site_id,duration_minutes").range(start, start + 999).execute().data or []
        rows.extend(chunk)
        if len(chunk) < 1000:
            break
        start += 1000
    mine = [r for r in rows if r["site_id"] in site_ids and r.get("duration_minutes") is not None and float(r["duration_minutes"]) >= OUTAGE_MIN_MIN]
    hours = [float(r["duration_minutes"]) / 60.0 for r in mine]
    return {"hours": [h for h in hours if h <= OUTAGE_MAX_H], "longer": sum(1 for h in hours if h > OUTAGE_MAX_H),
            "sites": len({r["site_id"] for r in mine})}


def _replay_import(pv_kwh, load_kwh, nominal, soc0_pct, floor_pct):
    """Hybrid replay of one site: battery serves down to `floor`, the grid covers the rest. Returns (grid import kWh, SoC %) per hour."""
    imp, soc = np.zeros(len(pv_kwh)), np.zeros(len(pv_kwh))
    e, lo = nominal * soc0_pct / 100.0, nominal * floor_pct / 100.0
    for i in range(len(pv_kwh)):
        net = pv_kwh[i] - load_kwh[i] / ETA_INVERTER
        if net >= 0:
            e = min(nominal, e + net * ETA_CHARGE)
        else:
            need = -net / ETA_DISCHARGE
            used = min(need, max(0.0, e - lo))
            e -= used
            imp[i] = (need - used) * ETA_DISCHARGE * ETA_INVERTER
        soc[i] = 100.0 * e / nominal
    return imp, soc


def _validate_hybrid(site: dict, h: pd.DataFrame, ghi: pd.Series, k: float) -> dict:
    """Replay a hybrid with the off-grid solar response and its own lowest battery level as floor; compare battery level and grid import.
    Only sites that really cycle their battery (not parked at 100 %) say anything about the dispatch."""
    kwp, nominal = float(site["pv_kwp"]), float(site["battery_nominal_kwh"])
    out = {"name": site["display_name"], "corr": None, "rmse_pct": None, "sim_share": None, "real_share": None, "gap_pts": None,
           "k_site": None, "accepted": False}
    j = h.join(ghi.rename("ghi"), how="inner").dropna(subset=["pv_w", "load_w", "soc_pct", "grid_w", "ghi"])
    if len(j) < 24 * MIN_OVERLAP_DAYS:
        return out
    bright = j[(j.soc_pct < 90) & (j.ghi > 300)]
    if len(bright) >= 50:
        out["k_site"] = float(((bright.pv_w / 1000.0) / (kwp * bright.ghi / 1000.0)).quantile(0.75))
    real_soc = j.soc_pct.values
    load = j.load_w.values / 1000.0
    if load.sum() / (len(j) / 24.0) < 1.0:
        return out
    imp, soc = _replay_import(k * kwp * j.ghi.values / 1000.0, load, nominal, float(real_soc[0]), float(np.percentile(real_soc, 2)))
    real_imp = np.clip(j.grid_w.values, 0, None) / 1000.0
    out["sim_share"], out["real_share"] = 100.0 * imp.sum() / load.sum(), 100.0 * real_imp.sum() / load.sum()
    out["gap_pts"] = out["real_share"] - out["sim_share"]
    out["corr"] = float(pd.Series(soc).corr(pd.Series(real_soc)))
    out["rmse_pct"] = float(np.sqrt(np.mean((soc - real_soc) ** 2)))
    cycles = float(np.percentile(real_soc, 95) - np.percentile(real_soc, 5)) >= 25.0 and out["real_share"] < 60.0
    out["accepted"] = bool(cycles and out["corr"] is not None and out["corr"] >= HYBRID_MIN_CORR)
    return out


def _validate_site(site: dict, h: pd.DataFrame, ghi: pd.Series) -> dict:
    """Calibrate k on bright hours where the battery was not full, then replay the site and compare battery levels."""
    kwp, nominal = float(site["pv_kwp"]), float(site["battery_nominal_kwh"])
    out = {"name": site["display_name"], "k": None, "corr": None, "rmse_pct": None, "accepted": False}
    j = h.join(ghi.rename("ghi"), how="inner").dropna(subset=["pv_w", "load_w", "soc_pct", "ghi"])
    bright = j[(j.soc_pct < 90) & (j.ghi > 300)]
    if len(bright) < 50:
        return out
    ratio = (bright.pv_w / 1000.0) / (kwp * bright.ghi / 1000.0)
    k = float(ratio.quantile(0.75))             # upper quartile = potential, not clipped/throttled hours
    real = j.soc_pct.values
    floor = max(0.0, min(PHYSICAL_FLOOR_PCT, float(real.min()) - 1.0))
    sim = _replay_soc(k * kwp * j.ghi.values / 1000.0, j.load_w.values / 1000.0, nominal, float(real[0]), floor)
    corr = float(pd.Series(sim).corr(pd.Series(real)))
    rmse = float(np.sqrt(np.mean((sim - real) ** 2)))
    out.update(k=k, corr=corr, rmse_pct=rmse, accepted=bool(corr >= MIN_CORR and rmse <= MAX_RMSE_PCT))
    return out


def _save(ds: dict) -> None:
    CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = CACHE_PATH.with_suffix(".tmp")
    with open(tmp, "wb") as fh:
        pickle.dump(ds, fh)
    tmp.replace(CACHE_PATH)


def refresh(blocking: bool = True) -> None:
    """Rebuild the dataset and write the cache. `blocking=False` does it on a background thread."""
    def work():
        try:
            ds = build_dataset()
            _save(ds)
            with _lock:
                _state.update(ds=ds, loaded_at=time.time())
        except Exception:                                   # noqa: BLE001 — best effort, the card just stays hidden
            log.warning("fleet_simulation: could not rebuild the dataset", exc_info=True)
        finally:
            with _lock:
                _state["building"] = False

    with _lock:
        if _state["building"]:
            return
        _state["building"] = True
    if blocking:
        work()
    else:
        threading.Thread(target=work, daemon=True, name="fleet-sim-refresh").start()


def get_dataset() -> dict | None:
    """The cached dataset (memory, then disk), or None while none exists. Starts a background rebuild when missing or stale."""
    with _lock:
        ds = _state["ds"]
    if ds is None and CACHE_PATH.exists():
        try:
            with open(CACHE_PATH, "rb") as fh:
                ds = pickle.load(fh)
            with _lock:
                _state.update(ds=ds, loaded_at=time.time())
        except Exception:                                   # noqa: BLE001
            ds = None
    if ds is None or ds.get("version") != DATASET_VERSION or time.time() - ds["built_at"] > STALE_HOURS * 3600:
        refresh(blocking=False)
    return ds


def daytime_load_share(ds: dict | None = None, start_h: int = 7, end_h: int = 17) -> float | None:
    """Median share of the daily load the fleet's sites draw while the sun is up (local `start_h`–`end_h`, default 07–17), from
    the same hourly load series the simulation uses. None when the dataset is not available yet."""
    ds = ds or get_dataset()
    if not ds or not ds.get("loads"):
        return None
    shares = []
    for load in ds["loads"].values():
        total = float(load.clip(lower=0).sum())
        if total <= 0:
            continue
        local_h = (load.index.hour + LOCAL_UTC_OFFSET_H) % 24
        day = float(load.clip(lower=0)[(local_h >= start_h) & (local_h < end_h)].sum())
        shares.append(day / total)
    return float(np.median(shares)) if len(shares) >= 3 else None


# ── the simulation ───────────────────────────────────────────────────────

_SC_CACHE: dict = {}


def _climate_scenarios(ds: dict, zone: str) -> dict | None:
    """One reference zone's multi-year weather x every fleet load pattern. A load pattern only spans the fleet's ~90 days, so its real
    days are cycled over the years (day-to-day load variety is kept; it is not paired with the weather of the day it was measured)."""
    z, loads = (ds.get("climate") or {}).get(zone), ds.get("loads") or {}
    if not z or not loads:
        return None
    shift = pd.Timedelta(hours=LOCAL_UTC_OFFSET_H)
    ghi = z["ghi"]
    day0 = (ghi.index[0] + shift).ceil("D") - shift                        # first local midnight
    n_days = int((ghi.index[-1] + pd.Timedelta(hours=1) - day0) / pd.Timedelta(days=1))
    index = pd.date_range(day0, periods=n_days * 24, freq="1h")
    g = ghi.reindex(index).values
    if np.isnan(g).mean() > 0.01 or n_days < 365:
        return None
    g = np.nan_to_num(g) / 1000.0
    unit = []
    for name, s in loads.items():
        d0 = (s.index[0] + shift).ceil("D") - shift
        nd = int((s.index[-1] + pd.Timedelta(hours=1) - d0) / pd.Timedelta(days=1))
        if nd < MIN_OVERLAP_DAYS:
            continue
        arr = s.reindex(pd.date_range(d0, periods=nd * 24, freq="1h")).values.reshape(nd, 24) / (s.sum() / (len(s) / 24.0))
        arr = arr[~np.isnan(arr).any(axis=1)]                              # whole days only
        if len(arr) < MIN_OVERLAP_DAYS:
            continue
        unit.append(arr[np.arange(n_days) % len(arr)].reshape(-1))
    if not unit:
        return None
    S = len(unit)
    counted = np.ones((S, n_days), dtype=bool)
    counted[:, :WARMUP_DAYS] = False
    years = (index[::24] + shift).year.values
    return {"ghi": np.tile(g, (S, 1)), "unit": np.array(unit), "counted": counted, "valid": np.ones((S, n_days * 24), dtype=bool),
            "n_days": n_days, "n": S, "locations": 1, "patterns": S, "index": index, "years": years, "zone": zone,
            "zone_label": z["label"]}


def _scenarios(ds: dict, zone: str | None = None) -> dict | None:
    """Scenarios for a design run. With `zone` (and that zone's multi-year history in the dataset): the zone's weather x the fleet's load
    patterns over all the years; otherwise the fleet's own ~90-day window. Cached per dataset and zone."""
    key = (id(ds), zone if zone and (ds.get("climate") or {}).get(zone) else None)
    if key not in _SC_CACHE:
        if len(_SC_CACHE) > 8:
            _SC_CACHE.clear()
        _SC_CACHE[key] = _climate_scenarios(ds, key[1]) if key[1] else _fleet_scenarios(ds)
        if _SC_CACHE[key] is None and key[1]:
            _SC_CACHE[key] = _fleet_scenarios(ds)                          # zone data unusable -> the fleet window
    return _SC_CACHE[key]


def _fleet_scenarios(ds: dict) -> dict | None:
    """Stack every (weather location x load pattern) pair onto one local-midnight-aligned hourly grid."""
    weather, loads = ds["weather"], ds["loads"]
    if not weather or not loads:
        return None
    first = min(min(s.index[0] for s in weather.values()), min(s.index[0] for s in loads.values()))
    last = max(max(s.index[-1] for s in weather.values()), max(s.index[-1] for s in loads.values()))
    shift = pd.Timedelta(hours=LOCAL_UTC_OFFSET_H)
    day0 = (first + shift).floor("D") - shift
    n_days = int(np.ceil((last - day0) / pd.Timedelta(days=1))) + 1
    index = pd.date_range(day0, periods=n_days * 24, freq="1h")
    ghi_by_loc = {k: s.reindex(index).values for k, s in weather.items()}
    load_by_site = {k: s.reindex(index).values / (s.sum() / (len(s) / 24.0)) for k, s in loads.items()}   # kW per (kWh/day)
    ghi, unit, names = [], [], []
    for (loc, g), (name, l) in [(a, b) for a in ghi_by_loc.items() for b in load_by_site.items()]:
        ok = ~np.isnan(g) & ~np.isnan(l)
        if ok.sum() < 24 * MIN_OVERLAP_DAYS:
            continue
        ghi.append(np.where(ok, g, 0.0) / 1000.0)            # kW/m2
        unit.append(np.where(ok, l, 0.0))
        names.append((loc, name, ok))
    if not ghi:
        return None
    ghi, unit = np.array(ghi), np.array(unit)
    valid = np.array([o for _, _, o in names])
    day_ok = valid.reshape(len(names), n_days, 24).all(axis=2)
    counted = day_ok & (np.cumsum(day_ok, axis=1) > WARMUP_DAYS)
    return {"ghi": ghi, "unit": unit, "counted": counted, "valid": valid, "n_days": n_days, "n": len(names),
            "locations": len({n[0] for n in names}), "patterns": len({n[1] for n in names}), "index": index}


def _run(sc: dict, k: float, daily_kwh: float, kwp: np.ndarray, batt: np.ndarray, floors: np.ndarray) -> dict:
    """Hour-by-hour balance for P (kWp, battery) pairs x F floors x S scenarios. Returns failing-day % and 90th-pct longest run."""
    S, T = sc["ghi"].shape
    P, F = len(kwp), len(floors)
    kwp3, nom3 = kwp[None, :, None], batt[None, :, None]
    lo = nom3 * (floors[:, None, None] / 100.0)
    e = np.broadcast_to(nom3, (F, P, S)).copy()
    uns_day = np.zeros((F, P, S, sc["n_days"]))
    low_day = np.ones((F, P, S, sc["n_days"]))                             # lowest level (share of nominal) reached each day
    full_day = np.zeros((F, P, S, sc["n_days"]), dtype=bool)               # the bank reached 100 % at some hour of the day
    for t in range(T):
        pv = k * kwp3 * sc["ghi"][:, t][None, None, :]                    # (1,P,S) kWh this hour
        net = pv - daily_kwh * sc["unit"][:, t][None, None, :] / ETA_INVERTER
        gain = np.minimum(nom3, e + net * ETA_CHARGE)
        need = -net / ETA_DISCHARGE
        avail = np.maximum(0.0, e - lo)
        short = np.maximum(0.0, need - avail)
        e = np.where(net >= 0, gain, e - np.minimum(need, avail))
        uns_day[..., t // 24] += short * ETA_DISCHARGE * ETA_INVERTER
        low_day[..., t // 24] = np.minimum(low_day[..., t // 24], e / nom3)
        full_day[..., t // 24] |= e >= nom3 * FULL_LEVEL
    counted = sc["counted"][None, None]                                    # (1,1,S,D)
    fail = (uns_day > FAIL_KWH) & counted
    fail_pct = 100.0 * fail.sum(axis=(2, 3)) / max(1, counted.sum())
    run = np.zeros((F, P, S)); best = np.zeros((F, P, S))
    for d in range(sc["n_days"]):
        run = np.where(counted[..., d], (run + 1) * fail[..., d], 0.0)
        best = np.maximum(best, run)
    unserved_pct = 100.0 * (uns_day * counted).sum(axis=(2, 3)) / max(1e-9, daily_kwh * counted.sum())
    out_years = {}
    if sc.get("years") is not None:                                        # multi-year climate: days a year without full service
        yrs = sc["years"]
        per_year = np.stack([(fail & (yrs == y)[None, None, None, :]).sum(axis=3) for y in np.unique(yrs)], axis=-1)   # (F,P,S,Y)
        days_in = np.array([((yrs == y) & True).sum() for y in np.unique(yrs)], dtype=float)
        scale = (365.0 / days_in)[None, None, None, :]
        out_years = {"fail_days_year_mean": (per_year * scale).mean(axis=(2, 3)),
                     "fail_days_year_worst": np.percentile((per_year * scale).max(axis=3), 90, axis=2),
                     # per load pattern (F,P,S): its average over the years and its worst year — the tiers read these
                     "fail_days_year_pattern": (per_year * scale).mean(axis=3),
                     "fail_days_year_pattern_worst": (per_year * scale).max(axis=3)}
    # Typical lowest level of a day (median over every counted day of every scenario), % of the nominal capacity.
    soc_typ = 100.0 * np.nanmedian(np.where(counted, low_day, np.nan).reshape(F, P, -1), axis=2)
    # Share of days the bank is recharged to 100 %, per load pattern (F,P,S): the daily-recharge goal reads this.
    full_pattern = 100.0 * (full_day & counted).sum(axis=3) / np.maximum(1, counted.sum(axis=3))
    return {"fail_pct": fail_pct, "streak_p90": np.percentile(best, 90, axis=2), "unserved_pct": unserved_pct, "soc_typ_pct": soc_typ,
            "full_days_pattern": full_pattern, **out_years}


def _meets(res: dict) -> np.ndarray:
    return (res["fail_pct"] <= TARGET_FAIL_PCT) & (res["streak_p90"] <= TARGET_STREAK_DAYS)


def design(ds: dict, daily_kwh: float, kwp: float, *, reserve_pct: float,
           compare_batteries: dict[str, float] | None = None) -> dict | None:
    """Smallest battery meeting the target for `daily_kwh` kWh/day and `kwp` kWp, plus how given batteries would have fared.

    Two floors: the physical one (the bank may be emptied to PHYSICAL_FLOOR_PCT) and the design reserve (`reserve_pct` is never
    touched). Returns None when the dataset cannot support a simulation."""
    k = ds.get("k")
    sc = _scenarios(ds)
    if not k or not sc or daily_kwh <= 0 or kwp <= 0:
        return None
    reserve = float(min(max(reserve_pct, PHYSICAL_FLOOR_PCT), 60.0))
    floors = np.array([PHYSICAL_FLOOR_PCT, reserve])
    grid = daily_kwh * np.linspace(0.4, 6.0, 57)                           # candidate batteries, ~0.1 day of load apart
    extras = {n: float(b) for n, b in (compare_batteries or {}).items() if b and b > 0}
    cands = np.concatenate([grid, np.array(list(extras.values()))]) if extras else grid
    res = _run(sc, k, daily_kwh, np.full(len(cands), kwp), cands, floors)
    ok = _meets(res)

    def smallest(f):
        idx = np.where(ok[f, :len(grid)])[0]
        return float(grid[idx[0]]) if len(idx) else None

    out = {"k": k, "scenarios": sc["n"], "locations": sc["locations"], "patterns": sc["patterns"],
           "days": int(sc["counted"].sum()), "window": ds["window"], "reserve_pct": reserve, "kwp": kwp, "daily_kwh": daily_kwh,
           "battery_min_physical": smallest(0), "battery_min_reserve": smallest(1),
           "compare": [{"name": n, "battery": b,
                        "fail_pct_physical": float(res["fail_pct"][0, len(grid) + i]),
                        "fail_pct_reserve": float(res["fail_pct"][1, len(grid) + i]),
                        "streak_p90": float(res["streak_p90"][0, len(grid) + i]),
                        "soc_typ_pct": float(res["soc_typ_pct"][0, len(grid) + i])} for i, (n, b) in enumerate(extras.items())],
           "validation": [v for v in ds["validation"]]}
    # Panels: with the reserve-respecting battery (or the physical one if that is unreachable), the smallest array that meets the target.
    battery = out["battery_min_reserve"] or out["battery_min_physical"]
    if battery:
        kwps = daily_kwh * np.linspace(0.3, 2.2, 20)
        res_k = _run(sc, k, daily_kwh, kwps, np.full(len(kwps), battery), floors[:1] if battery == out["battery_min_physical"] else floors[1:])
        good = np.where(_meets(res_k)[0])[0]
        out["kwp_min"] = float(kwps[good[0]]) if len(good) else None
        out["kwp_min_for_battery"] = float(battery)
    else:
        out["kwp_min"], out["kwp_min_for_battery"] = None, None
    return out


_CHEAPEST_CACHE: dict = {}


def _tier(pattern_days: np.ndarray, pattern_worst: np.ndarray, days: float, worst: float, share_pct: float,
          pattern_full: np.ndarray | None = None, full: float | None = None) -> dict:
    """Per (kWp, battery) pair, from per-pattern results (P,S): the share of the fleet's load patterns served at the goal (average
    days a year <= `days`, worst year <= `worst` and, with `full`, the bank recharged to 100 % on at least `full` % of the days), and
    the days a year / worst year / recharge days of the pattern at the tier's position (the `share_pct` percentile), which is what
    the tier reports."""
    ok = (pattern_days <= days + 1e-9) & (pattern_worst <= worst + 1e-9)
    if full is not None and pattern_full is not None:
        ok &= pattern_full >= full - 1e-9
    out = {"served_pct": 100.0 * ok.mean(axis=1),
           "days": np.percentile(pattern_days, share_pct, axis=1, method="inverted_cdf"),
           "worst": np.percentile(pattern_worst, share_pct, axis=1, method="inverted_cdf")}
    if pattern_full is not None:
        out["full"] = np.percentile(pattern_full, 100.0 - share_pct, axis=1, method="inverted_cdf")
    return out


def cheapest_design(ds: dict, zone: str, daily_kwh: float, targets: dict[str, dict], *, kwp_max: float,
                    usd_per_kwp: float, usd_per_kwh: float) -> dict | None:
    """For each named target, the cheapest array + battery that keeps the days a year without full service (average over the zone's
    real years x the fleet's load patterns) at or under it. A target is {"days", "kwp_min", "kwh_min"} (+ optional "worst": the worst-year days it must not exceed): the minimum array / battery the
    other goals already ask for (they are floors, never lowered). Every pair on a grid of kWp x battery is replayed once, then each
    target takes the lowest-cost pair above its floors. Returns {name: {kwp, battery_kwh, days_year, days_year_worst, soc_typ_pct,
    cost_usd, met, ...}} (`met` False: nothing on the grid reaches the target, the best one is returned), or None when the zone has no
    usable history. Cached."""
    k = ds.get("k")
    if not k or daily_kwh <= 0:
        return None
    key = (id(ds), zone, round(daily_kwh, 3), tuple(sorted((n, tuple(round(x, 2) for x in t.values())) for n, t in targets.items())),
           round(kwp_max, 2), round(usd_per_kwp), round(usd_per_kwh))
    if key in _CHEAPEST_CACHE:
        return _CHEAPEST_CACHE[key]
    sc = _scenarios(ds, zone)
    if not sc or sc.get("zone") != zone:
        return None
    kwp_lo = min(t["kwp_min"] for t in targets.values())
    kwh_lo = min(t["kwh_min"] for t in targets.values())
    kwps = np.unique(np.concatenate([np.linspace(kwp_lo, max(kwp_max, kwp_lo), 15), [t["kwp_min"] for t in targets.values()]]))
    batts = np.unique(np.concatenate([np.linspace(max(kwh_lo, daily_kwh * 0.4), daily_kwh * 6.0, 26), [t["kwh_min"] for t in targets.values()]]))
    pk, pb = np.meshgrid(kwps, batts, indexing="ij")
    pk, pb = pk.reshape(-1), pb.reshape(-1)
    res = _run(sc, k, daily_kwh, pk, pb, np.array([PHYSICAL_FLOOR_PCT]))
    days, worst, soc = res["fail_days_year_mean"][0], res["fail_days_year_worst"][0], res["soc_typ_pct"][0]
    cost = usd_per_kwp * pk + usd_per_kwh * pb
    out = {}
    for name, t in targets.items():
        allowed = np.where((pk >= t["kwp_min"] - 1e-9) & (pb >= t["kwh_min"] - 1e-9))[0]
        share = t.get("share")
        if share:                                   # tier: a share of the fleet's load patterns must be served at the goal
            tr = _tier(res["fail_days_year_pattern"][0], res["fail_days_year_pattern_worst"][0], t["days"], t.get("worst", np.inf), share)
            d_t, w_t, served = tr["days"], tr["worst"], tr["served_pct"]
            ok = allowed[served[allowed] >= share - 1e-9]
            i = int(ok[np.argmin(cost[ok])]) if len(ok) else int(allowed[np.argmax(served[allowed])])
        else:
            d_t, w_t, served = days, worst, None
            ok = allowed[(days[allowed] <= t["days"]) & (worst[allowed] <= t.get("worst", np.inf) + 1e-9)]
            i = int(ok[np.argmin(cost[ok])]) if len(ok) else int(allowed[np.argmin(days[allowed])])
        out[name] = {"kwp": float(pk[i]), "battery_kwh": float(pb[i]), "days_year": float(d_t[i]), "days_year_worst": float(w_t[i]),
                     "soc_typ_pct": float(soc[i]), "cost_usd": float(cost[i]), "met": bool(len(ok)), "target": float(t["days"]),
                     "share_pct": float(share) if share else None, "served_pct": float(served[i]) if served is not None else None,
                     "patterns": int(sc["n"]),
                     "zone": zone, "zone_label": sc.get("zone_label"), "years": int(len(np.unique(sc["years"])))}
    if len(_CHEAPEST_CACHE) > 100:
        _CHEAPEST_CACHE.clear()
    _CHEAPEST_CACHE[key] = out
    return out


def scaled_design(ds: dict, zone: str, daily_kwh: float, kwp_unit: float, kwh_unit: float, *, days: float, share_pct: float,
                  worst: float = 0.0, f_min: float = 0.0, usd_per_kwp: float = 0.0, usd_per_kwh: float = 0.0,
                  full_pct: float | None = None) -> dict | None:
    """The smallest array + battery in a FIXED panel/battery mix (kwp_unit : kwh_unit) that serves `share_pct` of the fleet's load
    patterns at the goal (days a year <= `days`, worst year <= `worst`) with the zone's real years, scaled by at least `f_min`.
    Panels and battery grow together: a bigger bank has to be recharged the next day (Oscar, 2026-12-08). Same return shape as one
    entry of `cheapest_design` plus `scale`; `met` False -> the biggest scale tried. None when the zone has no usable history. Cached."""
    k = ds.get("k")
    if not k or daily_kwh <= 0 or kwp_unit <= 0 or kwh_unit <= 0:
        return None
    key = ("scaled", id(ds), zone, round(daily_kwh, 3), round(kwp_unit, 3), round(kwh_unit, 3), days, share_pct, worst, round(f_min, 3),
           round(usd_per_kwp), round(usd_per_kwh), full_pct)
    if key in _CHEAPEST_CACHE:
        return _CHEAPEST_CACHE[key]
    sc = _scenarios(ds, zone)
    if not sc or sc.get("zone") != zone:
        return None
    fs_ = np.unique(np.concatenate([np.arange(0.2, 4.0, 0.025), [max(f_min, 0.2)]]))
    fs_ = fs_[fs_ >= f_min - 1e-9]
    pk, pb = kwp_unit * fs_, kwh_unit * fs_
    res = _run(sc, k, daily_kwh, pk, pb, np.array([PHYSICAL_FLOOR_PCT]))
    tr = _tier(res["fail_days_year_pattern"][0], res["fail_days_year_pattern_worst"][0], days, worst, share_pct,
               res["full_days_pattern"][0], full_pct)
    ok = np.where(tr["served_pct"] >= share_pct - 1e-9)[0]
    i = int(ok[0]) if len(ok) else len(fs_) - 1
    out = {"kwp": float(pk[i]), "battery_kwh": float(pb[i]), "scale": float(fs_[i]), "days_year": float(tr["days"][i]),
           "days_year_worst": float(tr["worst"][i]), "soc_typ_pct": float(res["soc_typ_pct"][0][i]),
           "cost_usd": float(usd_per_kwp * pk[i] + usd_per_kwh * pb[i]), "met": bool(len(ok)), "target": float(days),
           "share_pct": float(share_pct), "served_pct": float(tr["served_pct"][i]), "patterns": int(sc["n"]),
           "full_days_pct": float(tr["full"][i]), "full_target": full_pct,
           "zone": zone, "zone_label": sc.get("zone_label"), "years": int(len(np.unique(sc["years"])))}
    if len(_CHEAPEST_CACHE) > 100:
        _CHEAPEST_CACHE.clear()
    _CHEAPEST_CACHE[key] = out
    return out


def evaluate_zone(ds: dict, zone: str, daily_kwh: float, kwp: float, battery_kwh: float, *,
                  share_pct: float | None = None, goal_days: float | None = None, goal_worst: float | None = None,
                  full_goal: float | None = None) -> dict | None:
    """How one given array + battery fares in a zone's real years: days a year without full service (5-year average and the 90th
    percentile worst year) and the typical lowest daily level. With `share_pct` (a tier) the days are those of the load pattern at that
    position of the fleet's distribution, and with `goal_days` also the share of patterns served at the goal. None when the zone has
    no usable history."""
    k = ds.get("k")
    if not k or daily_kwh <= 0 or kwp <= 0 or battery_kwh <= 0:
        return None
    key = ("eval", id(ds), zone, round(daily_kwh, 3), round(kwp, 2), round(battery_kwh, 2), share_pct, goal_days, goal_worst, full_goal)
    if key in _CHEAPEST_CACHE:
        return _CHEAPEST_CACHE[key]
    sc = _scenarios(ds, zone)
    if not sc or sc.get("zone") != zone:
        return None
    r = _run(sc, k, daily_kwh, np.array([kwp]), np.array([battery_kwh]), np.array([PHYSICAL_FLOOR_PCT]))
    out = {"days_year": float(r["fail_days_year_mean"][0, 0]), "days_year_worst": float(r["fail_days_year_worst"][0, 0]),
           "soc_typ_pct": float(r["soc_typ_pct"][0, 0]), "zone": zone, "zone_label": sc.get("zone_label"), "years": int(len(np.unique(sc["years"]))),
           "patterns": int(sc["n"]), "share_pct": share_pct, "served_pct": None,
           "full_days_pct": float(np.median(r["full_days_pattern"][0][0])), "full_target": full_goal}
    if share_pct:
        tr = _tier(r["fail_days_year_pattern"][0], r["fail_days_year_pattern_worst"][0],
                   float(goal_days) if goal_days is not None else np.inf, float(goal_worst) if goal_worst is not None else np.inf, share_pct,
                   r["full_days_pattern"][0], full_goal)
        out.update(days_year=float(tr["days"][0]), days_year_worst=float(tr["worst"][0]), full_days_pct=float(tr["full"][0]),
                   served_pct=float(tr["served_pct"][0]) if goal_days is not None else None)
    _CHEAPEST_CACHE[key] = out
    return out


def max_battery_table(ds: dict, zone: str, daily_kwh: float, kwps: list[float], batteries_kwh: list[float], *, full_pct: float,
                      share_pct: float = 75.0, hybrid_reserve_pct: float | None = None) -> list[float] | None:
    """For each array size (kWp), the largest of the candidate bank sizes (kWh) that it still recharges to 100 % on at least `full_pct` %
    of the days, with the zone's real years (off-grid: the load pattern at the `share_pct` position of the fleet; hybrid, with
    `hybrid_reserve_pct`: the typical pattern). 0 when not even the smallest does. Every pair runs in one replay. None when the zone
    has no usable history."""
    k = ds.get("k")
    sc = _scenarios(ds, zone)
    cands = sorted({round(float(x), 2) for x in batteries_kwh if x and x > 0})
    ks = [round(float(x), 3) for x in kwps]
    if not k or not sc or sc.get("zone") != zone or daily_kwh <= 0 or not ks or not cands:
        return None
    key = ("maxbatt", id(ds), zone, round(daily_kwh, 3), tuple(ks), tuple(cands), full_pct, share_pct, hybrid_reserve_pct)
    if key in _CHEAPEST_CACHE:
        return _CHEAPEST_CACHE[key]
    pk = np.repeat(np.array(ks, dtype=float), len(cands))
    pb = np.tile(np.array(cands), len(ks))
    if hybrid_reserve_pct is not None:
        reserve = float(min(max(hybrid_reserve_pct, PHYSICAL_FLOOR_PCT), 60.0))
        full = _run_hybrid(sc, k, daily_kwh, np.maximum(pk, 0.01), pb, reserve)["full_days_pct"]
    else:
        r = _run(sc, k, daily_kwh, np.maximum(pk, 0.01), pb, np.array([PHYSICAL_FLOOR_PCT]))
        full = np.percentile(r["full_days_pattern"][0], 100.0 - share_pct, axis=1, method="inverted_cdf")
    full = np.asarray(full).reshape(len(ks), len(cands))
    out = []
    for row in full:
        ok = np.where(row >= full_pct - 0.5)[0]
        out.append(float(cands[ok[-1]]) if len(ok) else 0.0)
    if len(_CHEAPEST_CACHE) > 100:
        _CHEAPEST_CACHE.clear()
    _CHEAPEST_CACHE[key] = out
    return out


_SOC_BATT_CACHE: dict = {}


def battery_for_typical_soc(ds: dict, daily_kwh: float, kwp: float, target_pct: float) -> dict | None:
    """Smallest battery (nominal kWh) whose typical lowest daily level stays at or above `target_pct`, for this load and array,
    replayed against the fleet's real sun and load patterns (bank usable down to PHYSICAL_FLOOR_PCT).
    Returns {"kwh": float | None (None = no battery up to 6 days of load gets there), "soc_pct": level reached} or None when
    the dataset cannot support a simulation."""
    k = ds.get("k")
    if not k or daily_kwh <= 0 or kwp <= 0:
        return None
    key = (id(ds), round(daily_kwh, 3), round(kwp, 2), round(target_pct, 1))
    if key in _SOC_BATT_CACHE:
        return _SOC_BATT_CACHE[key]
    sc = _scenarios(ds)
    if not sc:
        return None
    grid = daily_kwh * np.linspace(0.4, 6.0, 57)
    res = _run(sc, k, daily_kwh, np.full(len(grid), kwp), grid, np.array([PHYSICAL_FLOOR_PCT]))
    soc = res["soc_typ_pct"][0]
    idx = np.where(soc >= target_pct)[0]
    out = {"kwh": float(grid[idx[0]]) if len(idx) else None, "soc_pct": float(soc[idx[0]] if len(idx) else soc[-1])}
    if len(_SOC_BATT_CACHE) > 200:
        _SOC_BATT_CACHE.clear()
    _SOC_BATT_CACHE[key] = out
    return out


# ── hybrid ───────────────────────────────────────────────────────────────

def _run_hybrid(sc: dict, k: float, daily_kwh: float, kwp: np.ndarray, batt: np.ndarray, floor_pct: float, keep_state: bool = False) -> dict:
    """Hour-by-hour balance for P (kWp, battery) pairs x S scenarios with the grid as fallback.
    Returns grid-import % of the load, % of nights carried to sunrise by solar+battery, and (optionally) the battery energy per hour."""
    S, T = sc["ghi"].shape
    P = len(batt)
    local_h = np.arange(T) % 24
    night = (local_h >= NIGHT_START_H) | (local_h < NIGHT_END_H)
    night_id = (np.arange(T) - NIGHT_START_H) // 24 + 1
    n_nights = int(night_id.max()) + 1
    counted_h = np.repeat(sc["counted"], 24, axis=1)[:, :T]                               # (S,T)
    nom, lo = batt[:, None], batt[:, None] * floor_pct / 100.0
    e = np.broadcast_to(nom, (P, S)).copy()
    imp_total = np.zeros((P, S))
    night_imp = np.zeros((P, S, n_nights))
    n_days = T // 24
    full_day = np.zeros((P, S, n_days), dtype=bool)                                       # the bank reached 100 % that day
    state = np.zeros((P, S, T), dtype=np.float32) if keep_state else None
    for t in range(T):
        pv = k * kwp[:, None] * sc["ghi"][:, t][None, :]
        net = pv - daily_kwh * sc["unit"][:, t][None, :] / ETA_INVERTER
        gain = np.minimum(nom, e + net * ETA_CHARGE)
        need = -net / ETA_DISCHARGE
        avail = np.maximum(0.0, e - lo)
        short = np.maximum(0.0, need - avail)
        e = np.where(net >= 0, gain, e - np.minimum(need, avail))
        imp = short * ETA_DISCHARGE * ETA_INVERTER
        imp_total += imp * counted_h[:, t][None, :]
        if night[t]:
            night_imp[:, :, night_id[t]] += imp
        if t // 24 < n_days:
            full_day[:, :, t // 24] |= e >= nom * FULL_LEVEL
        if keep_state:
            state[:, :, t] = e
    # a night counts when all its 12 hours are inside valid, post-warm-up data
    valid = sc["valid"]
    night_ok_mask = np.zeros((S, n_nights), dtype=bool)
    for n in range(WARMUP_DAYS + 1, n_nights):
        idx = np.where((night_id == n) & night)[0]
        if len(idx) == 12:
            night_ok_mask[:, n] = valid[:, idx].all(axis=1)
    carried = (night_imp <= FAIL_KWH) & night_ok_mask[None]
    load_total = daily_kwh * (sc["unit"] * counted_h).sum(axis=1)                        # (S,)
    cd = sc["counted"][:, :n_days][None]                                                  # (1,S,D)
    full_s = 100.0 * (full_day & cd).sum(axis=2) / np.maximum(1, cd.sum(axis=2))           # (P,S)
    return {"import_pct": 100.0 * imp_total.sum(axis=1) / max(1e-9, load_total.sum()),
            "full_days_pct": np.median(full_s, axis=1),                                   # typical load pattern
            "nights_ok_pct": 100.0 * carried.sum(axis=(1, 2)) / max(1, night_ok_mask.sum() * 1),
            "state": state, "counted_h": counted_h}


def _outage_survival(sc: dict, daily_kwh: float, batt: np.ndarray, state: np.ndarray, counted_h: np.ndarray, horizon: int = int(OUTAGE_MAX_H)) -> list[np.ndarray]:
    """For each battery: hours the critical load would have been served if the grid failed at each hour of the dataset (no sun counted,
    battery released down to the physical floor). One sorted array per battery."""
    S, T = sc["ghi"].shape
    need = daily_kwh * sc["unit"] / (ETA_INVERTER * ETA_DISCHARGE)                         # (S,T) battery kWh per hour
    cs = np.concatenate([np.zeros((S, 1)), np.cumsum(need, axis=1)], axis=1)               # (S,T+1)
    starts = np.arange(T - horizon - 1)
    out = []
    for p in range(len(batt)):
        vals = []
        for s in range(S):
            ok = counted_h[s, starts] & sc["valid"][s, starts]
            if not ok.any():
                continue
            t = starts[ok]
            avail = np.maximum(0.0, state[p, s, t].astype(float) - batt[p] * PHYSICAL_FLOOR_PCT / 100.0)
            reach = np.searchsorted(cs[s], cs[s, t + 1] + avail, side="right") - 1
            vals.append(np.minimum(reach - (t + 1), horizon))
        out.append(np.sort(np.concatenate(vals)) if vals else np.zeros(0))
    return out


def _coverage_pct(surv_sorted: np.ndarray, durations_h: list[float]) -> float:
    """Average over the real outages of the share of start times at which the battery would have outlasted that outage."""
    if not len(surv_sorted) or not durations_h:
        return float("nan")
    need = np.ceil(np.array(durations_h))
    share = 1.0 - np.searchsorted(surv_sorted, need, side="left") / len(surv_sorted)
    return float(100.0 * share.mean())


def design_hybrid(ds: dict, critical_daily_kwh: float, kwp: float, *, reserve_pct: float,
                  compare_batteries: dict[str, float] | None = None, zone: str | None = None) -> dict | None:
    """Hybrid design test: real sun + fleet load patterns + real grid outages. See the module docstring.
    With `zone`, the sun is that climate zone's multi-year history instead of the fleet's ~90-day window."""
    hyb = ds.get("hybrid")
    k = ds.get("k")
    sc = _scenarios(ds, zone)
    if hyb is None or not k or not sc or critical_daily_kwh <= 0 or kwp <= 0:
        return None
    reserve = float(min(max(reserve_pct, PHYSICAL_FLOOR_PCT), 60.0))
    durations = hyb["outages"]["hours"]
    have_outages = len(durations) >= MIN_OUTAGES
    grid = critical_daily_kwh * np.linspace(0.4, 6.0, 29)
    extras = {n: float(b) for n, b in (compare_batteries or {}).items() if b and b > 0}
    cands = np.concatenate([grid, np.array(list(extras.values()))]) if extras else grid
    run = _run_hybrid(sc, k, critical_daily_kwh, np.full(len(cands), kwp), cands, reserve, keep_state=True)
    surv = _outage_survival(sc, critical_daily_kwh, cands, run["state"], run["counted_h"])
    gap = hyb.get("gap_pts")

    def adj(x):
        return None if gap is None else float(min(100.0, x + gap))

    def first(mask):
        idx = np.where(mask[:len(grid)])[0]
        return float(grid[idx[0]]) if len(idx) else None

    cover = np.array([_coverage_pct(s, durations) for s in surv]) if have_outages else np.full(len(cands), np.nan)
    out = {"k": k, "scenarios": sc["n"], "locations": sc["locations"], "patterns": sc["patterns"], "days": int(sc["counted"].sum()),
           "window": ds["window"], "reserve_pct": reserve, "kwp": kwp, "daily_kwh": critical_daily_kwh,
           "zone": sc.get("zone"), "zone_label": sc.get("zone_label"),
           "years": int(len(set(sc["years"]))) if sc.get("years") is not None else None,
           "gap_pts": gap, "gap_range": hyb.get("gap_range"), "gap_sites": hyb.get("accepted", 0),
           "night_target": NIGHT_TARGET_PCT, "outage_target": OUTAGE_TARGET_PCT,
           "battery_min_nights": first(run["nights_ok_pct"] >= NIGHT_TARGET_PCT),
           "battery_min_backup": first(cover >= OUTAGE_TARGET_PCT) if have_outages else None,
           "outages": {"n": len(durations), "sites": hyb["outages"]["sites"], "longer": hyb["outages"]["longer"], "enough": have_outages,
                       "median_h": float(np.median(durations)) if durations else None,
                       "p90_h": float(np.percentile(durations, 90)) if durations else None},
           "compare": [], "validation": hyb["validation"], "k_sites": hyb.get("k_sites") or []}
    for i, (n, b) in enumerate(extras.items()):
        j = len(grid) + i
        sv = surv[j]
        out["compare"].append({"name": n, "battery": b, "import_pct": float(run["import_pct"][j]), "import_pct_adj": adj(run["import_pct"][j]),
                               "nights_ok_pct": float(run["nights_ok_pct"][j]),
                               "outage_cover_pct": None if not have_outages else float(cover[j]),
                               "backup_p10_h": float(np.percentile(sv, 10)) if len(sv) else None,
                               "backup_median_h": float(np.median(sv)) if len(sv) else None})
    # Panels: more kWp with the formula (or first compared) battery
    ref_b = next(iter(extras.values()), None) or out["battery_min_nights"]
    if ref_b:
        factors = np.array([0.6, 0.8, 1.0, 1.25, 1.5])
        rk = _run_hybrid(sc, k, critical_daily_kwh, kwp * factors, np.full(len(factors), ref_b), reserve)
        out["kwp_curve"] = [{"kwp": float(kwp * f), "factor": float(f), "import_pct": float(rk["import_pct"][i]),
                             "import_pct_adj": adj(rk["import_pct"][i]), "nights_ok_pct": float(rk["nights_ok_pct"][i])}
                            for i, f in enumerate(factors)]
        out["kwp_curve_battery"] = float(ref_b)
    return out


_HYB_CACHE: dict = {}
_SERVED_CACHE: dict = {}


def hybrid_solar_served_pct(ds: dict, daily_kwh: float, pairs: list[tuple[float, float]], *, reserve_pct: float,
                            lat=None, lon=None) -> list[float | None]:
    """For each (kWp, battery kWh): % of the site's load served by solar + battery (the grid import avoided), replayed hour by hour with the
    zone's real weather (or the fleet window) and the fleet's real load shapes, plus the gap measured on cycling hybrids (a replay
    under-states real grid import). One list item per pair; None for all when the fleet dataset cannot run a hybrid replay."""
    hyb, k = (ds or {}).get("hybrid"), (ds or {}).get("k")
    none = [None] * len(pairs)
    if not (hyb and k) or daily_kwh <= 0 or not pairs:
        return none
    zone = nearest_zone(ds, lat, lon) if (lat is not None and lon is not None) else None
    sc = _scenarios(ds, zone)
    if not sc:
        return none
    reserve = float(min(max(reserve_pct, PHYSICAL_FLOOR_PCT), 60.0))
    gap = hyb.get("gap_pts") or 0.0
    keys = [(ds.get("built_at"), zone, round(float(daily_kwh), 2), round(float(kw), 2), round(float(b), 2), round(reserve, 1)) for kw, b in pairs]
    missing = [i for i, key in enumerate(keys) if key not in _SERVED_CACHE]
    if missing:
        kwp = np.array([float(pairs[i][0]) for i in missing])
        batt = np.array([max(0.0, float(pairs[i][1])) for i in missing])
        run = _run_hybrid(sc, k, float(daily_kwh), kwp, batt, reserve)
        for j, i in enumerate(missing):
            _SERVED_CACHE[keys[i]] = float(max(0.0, min(100.0, 100.0 - min(100.0, float(run["import_pct"][j]) + gap))))
    return [_SERVED_CACHE[key] for key in keys]


def hybrid_battery_for(ds: dict, zone: str, critical_daily_kwh: float, kwp: float, reserve_pct: float,
                       targets: dict[str, dict]) -> dict | None:
    """Smallest battery per column that meets the hybrid reliability goals with the zone's multi-year weather and the fleet's real grid
    outages. `targets`: {name: {"outage_pct", "night_pct"}} (a None target is not asked). Returns {name: {"kwh", "outage_cover_pct",
    "nights_ok_pct", "met", "zone_label", "years"}}, or None when the simulation cannot run (no outage data, no zone history...).
    One run at the given array serves every column, so Piso <= Optimo <= Techo holds."""
    key = (id(ds), zone, round(critical_daily_kwh, 2), round(kwp, 2), round(reserve_pct, 1),
           tuple(sorted((n, t.get("outage_pct"), t.get("night_pct")) for n, t in targets.items())))
    if key in _HYB_CACHE:
        return _HYB_CACHE[key]
    hyb, k = ds.get("hybrid"), ds.get("k")
    sc = _scenarios(ds, zone)
    if hyb is None or not k or not sc or sc.get("zone") != zone or critical_daily_kwh <= 0 or kwp <= 0:
        return None
    durations = hyb["outages"]["hours"]
    if len(durations) < MIN_OUTAGES:
        return None
    reserve = float(min(max(reserve_pct, PHYSICAL_FLOOR_PCT), 60.0))
    grid = critical_daily_kwh * np.linspace(0.3, 6.0, 40)
    run = _run_hybrid(sc, k, critical_daily_kwh, np.full(len(grid), kwp), grid, reserve, keep_state=True)
    surv = _outage_survival(sc, critical_daily_kwh, grid, run["state"], run["counted_h"])
    cover = np.array([_coverage_pct(s, durations) for s in surv])
    nights = np.asarray(run["nights_ok_pct"], dtype=float)
    out = {}
    for name, t in targets.items():
        ok = np.ones(len(grid), dtype=bool)
        if t.get("outage_pct") is not None:
            ok &= cover >= t["outage_pct"]
        if t.get("night_pct") is not None:
            ok &= nights >= t["night_pct"]
        idx = np.where(ok)[0]
        i = int(idx[0]) if len(idx) else len(grid) - 1
        out[name] = {"kwh": float(grid[i]), "outage_cover_pct": float(cover[i]), "nights_ok_pct": float(nights[i]), "met": bool(len(idx)),
                     "zone_label": sc["zone_label"], "years": int(len(set(sc["years"])))}
    if len(_HYB_CACHE) > 100:
        _HYB_CACHE.clear()
    _HYB_CACHE[key] = out
    return out


def hybrid_evaluate(ds: dict, zone: str, critical_daily_kwh: float, pairs: list[tuple[float, float]], reserve_pct: float) -> list[dict] | None:
    """For each (kWp, battery kWh): share of the fleet's real grid outages the battery outlasts and share of nights it carries to sunrise,
    with the zone's multi-year weather. None when the simulation cannot run (no outage data, no zone history...)."""
    hyb, k = ds.get("hybrid"), ds.get("k")
    sc = _scenarios(ds, zone)
    if hyb is None or not k or not sc or sc.get("zone") != zone or critical_daily_kwh <= 0 or not pairs:
        return None
    durations = hyb["outages"]["hours"]
    if len(durations) < MIN_OUTAGES:
        return None
    key = ("eval", id(ds), zone, round(critical_daily_kwh, 2), round(reserve_pct, 1), tuple((round(a, 2), round(b, 2)) for a, b in pairs))
    if key in _HYB_CACHE:
        return _HYB_CACHE[key]
    reserve = float(min(max(reserve_pct, PHYSICAL_FLOOR_PCT), 60.0))
    kwp = np.array([max(0.01, float(a)) for a, _ in pairs])
    batt = np.array([max(0.01, float(b)) for _, b in pairs])
    run = _run_hybrid(sc, k, critical_daily_kwh, kwp, batt, reserve, keep_state=True)
    surv = _outage_survival(sc, critical_daily_kwh, batt, run["state"], run["counted_h"])
    out = [{"outage_cover_pct": _coverage_pct(surv[i], durations), "nights_ok_pct": float(run["nights_ok_pct"][i]),
            "full_days_pct": float(run["full_days_pct"][i]),
            "zone_label": sc["zone_label"], "years": int(len(set(sc["years"])))} for i in range(len(pairs))]
    if len(_HYB_CACHE) > 100:
        _HYB_CACHE.clear()
    _HYB_CACHE[key] = out
    return out


def hybrid_kwp_for_recharge(ds: dict, zone: str, critical_daily_kwh: float, battery_kwh: float, reserve_pct: float,
                            full_pct: float, kwp_min: float = 0.0) -> float | None:
    """Smallest array (kWp, at least `kwp_min`) that recharges this hybrid bank to 100 % from the sun on at least `full_pct` % of the
    days (typical load pattern, zone's real years): the grid never charges the bank (Oscar, 2026-12-09). None when it cannot run."""
    k = ds.get("k")
    sc = _scenarios(ds, zone)
    if not k or not sc or sc.get("zone") != zone or critical_daily_kwh <= 0 or battery_kwh <= 0:
        return None
    key = ("hyb_rech", id(ds), zone, round(critical_daily_kwh, 2), round(battery_kwh, 2), round(reserve_pct, 1), full_pct, round(kwp_min, 2))
    if key in _HYB_CACHE:
        return _HYB_CACHE[key]
    reserve = float(min(max(reserve_pct, PHYSICAL_FLOOR_PCT), 60.0))
    unit = critical_daily_kwh / max(0.5, float(k) * float(sc["ghi"].sum()) / sc["ghi"].shape[0] / sc["n_days"])   # kWp that just meets the load
    grid = np.unique(np.concatenate([np.arange(0.5, 6.01, 0.1) * unit, [max(kwp_min, 0.01)]]))
    grid = grid[grid >= kwp_min - 1e-9]
    run = _run_hybrid(sc, k, critical_daily_kwh, grid, np.full(len(grid), float(battery_kwh)), reserve)
    idx = np.where(run["full_days_pct"] >= full_pct - 1e-9)[0]
    out = float(grid[idx[0]]) if len(idx) else float(grid[-1])
    if len(_HYB_CACHE) > 100:
        _HYB_CACHE.clear()
    _HYB_CACHE[key] = out
    return out


# ── grid zero (no battery, no export) ────────────────────────────────────

_GZ_CACHE: dict = {}
_GZ_X = np.concatenate([np.arange(0.02, 0.30, 0.02), np.arange(0.30, 1.51, 0.05)])    # kWp per (kWh/day of consumption)


def grid_zero_curve(ds: dict, zone: str, dc_ac_ratio: float) -> dict | None:
    """Share of the consumption a zero-export array with no battery avoids buying, hour by hour, as the array grows.
    Each hour the solar that is used is min(array output limited by the inverter, load); the rest is curtailed. The curve is
    per kWp of array per kWh/day of consumption (the answer scales with consumption), over the zone's real years x the fleet's load
    patterns. Returns {"x", "mean" (avg of the years, %), "worst" (worst year, %), "gen" (generation / consumption), "zone_label",
    "years"} or None when the zone has no usable history."""
    k = ds.get("k")
    sc = _scenarios(ds, zone) if k else None
    if not sc or sc.get("zone") != zone:
        return None
    key = (id(ds), zone, round(float(dc_ac_ratio), 2))
    if key in _GZ_CACHE:
        return _GZ_CACHE[key]
    ghi, unit = sc["ghi"], sc["unit"]
    yrs = np.repeat(sc["years"], 24)
    masks = [yrs == y for y in sorted(set(yrs))]
    load_y = np.array([unit[:, m].sum() for m in masks])
    mean, worst, gen = [], [], []
    for x in _GZ_X:
        pv = k * x * ghi
        used = np.minimum(np.minimum(pv, x / dc_ac_ratio), unit)
        red = np.array([used[:, m].sum() for m in masks]) / load_y
        mean.append(100.0 * red.mean())
        worst.append(100.0 * red.min())
        gen.append(float(pv.sum() / unit.sum()))
    out = {"x": _GZ_X, "mean": np.array(mean), "worst": np.array(worst), "gen": np.array(gen),
           "zone_label": sc["zone_label"], "years": int(len(masks))}
    if len(_GZ_CACHE) > 40:
        _GZ_CACHE.clear()
    _GZ_CACHE[key] = out
    return out


def grid_zero_reduction(ds: dict, zone: str, daily_kwh: float, kwp: float, dc_ac_ratio: float) -> dict | None:
    """What an array of `kwp` really avoids buying: {"mean_pct", "worst_pct", "use_pct" (share of its output that gets used),
    "zone_label", "years"}."""
    cur = grid_zero_curve(ds, zone, dc_ac_ratio)
    if cur is None or daily_kwh <= 0 or kwp <= 0:
        return None
    x = kwp / daily_kwh
    mean = float(np.interp(x, cur["x"], cur["mean"]))
    gen = float(np.interp(x, cur["x"], cur["gen"]))
    return {"mean_pct": mean, "worst_pct": float(np.interp(x, cur["x"], cur["worst"])),
            "use_pct": 100.0 * mean / 100.0 / gen if gen > 0 else None, "asym_pct": float(cur["mean"][-1]),
            "zone_label": cur["zone_label"], "years": cur["years"]}


def grid_zero_size(ds: dict, zone: str, daily_kwh: float, target_pct: float, dc_ac_ratio: float, basis: str = "mean") -> dict | None:
    """Smallest array (kWp) whose 5-year average reduction (`basis="mean"`) or worst-year reduction (`basis="worst"`) reaches
    `target_pct`; `reached` is False when no array on the curve gets there (the biggest one is returned with what it delivers)."""
    cur = grid_zero_curve(ds, zone, dc_ac_ratio)
    if cur is None or daily_kwh <= 0:
        return None
    y = cur["worst"] if basis == "worst" else cur["mean"]
    idx = np.where(y >= target_pct)[0]
    if len(idx):
        i = int(idx[0])
        x = float(np.interp(target_pct, [y[max(i - 1, 0)], y[i]], [cur["x"][max(i - 1, 0)], cur["x"][i]])) if i > 0 else float(cur["x"][0])
        reached = True
    else:
        x, reached = float(cur["x"][-1]), False
    kwp = x * daily_kwh
    r = grid_zero_reduction(ds, zone, daily_kwh, kwp, dc_ac_ratio)
    return {"kwp": kwp, "reached": reached, **(r or {})}
