"""Time-of-use tariffs (CNFL T-MT and the like): energy per kWh AND demand per kW, each by period (punta / valle / noche).

The wizard's flat/tiered estimator (`tariff_calculator.estimate_bill_crc`) only knows kWh blocks. A medium-voltage industrial bill is mostly
DEMAND (the highest 15-minute reading of each period, billed per kW), and solar barely moves it, so the saving cannot be read off a kWh
share. This module bills an hourly load, with and without the array, the way the distributor does:

    bill = sum over periods ( energy_p x kWh_p  +  demand_p x max kW_p )         (per calendar month, averaged over the years replayed)

Hours (local, CNFL "Disposiciones generales" item 8): punta 10:01-12:30 and 17:31-20:00 (its demand ignores Saturdays and Sundays);
valle 06:01-10:00 and 12:31-17:30; noche 20:01-06:00. The two half hours (12:00-12:30, 17:00-17:30 as hour slots) split their energy half
and half; the demand of a period only looks at its whole hours.

A demand reading is a 15-minute mean, the replay is hourly: each period's monthly maximum is raised by the plant's own measured ratio of
(highest 15-minute reading) / (highest hourly mean), `peak_uplift`. Not included, as everywhere else: IVA, bomberos, alumbrado público.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

PERIODS = ("punta", "valle", "noche")
LOCAL_UTC_OFFSET_H = -6

_PUNTA_WHOLE = (10, 11, 18, 19)
_VALLE_WHOLE = (6, 7, 8, 9, 13, 14, 15, 16)
_NOCHE_WHOLE = (20, 21, 22, 23, 0, 1, 2, 3, 4, 5)


def energy_weights() -> dict[str, np.ndarray]:
    """Share of each local hour slot that belongs to each period (sums to 1 per hour)."""
    w = {p: np.zeros(24) for p in PERIODS}
    for h in range(24):
        if h in _PUNTA_WHOLE:
            w["punta"][h] = 1.0
        elif h in (12, 17):
            w["punta"][h] = w["valle"][h] = 0.5
        elif h in _VALLE_WHOLE:
            w["valle"][h] = 1.0
        else:
            w["noche"][h] = 1.0
    return w


def demand_masks(hour: np.ndarray, weekday: np.ndarray) -> dict[str, np.ndarray]:
    return {"punta": np.isin(hour, _PUNTA_WHOLE) & (weekday < 5), "valle": np.isin(hour, _VALLE_WHOLE), "noche": np.isin(hour, _NOCHE_WHOLE)}


def rates_from_rows(rows: list[dict]) -> dict[str, dict] | None:
    """{period: {"energy": ₡/kWh, "demand": ₡/kW}} from `tariff_periods` rows; None unless all three periods are there."""
    out = {r["period"]: {"energy": float(r["energy_rate_crc"]), "demand": float(r.get("demand_rate_crc") or 0)} for r in rows or []}
    return out if all(p in out for p in PERIODS) else None


# Billed demand seen in the plant's real CNFL bills (Jan 2021 - Mar 2022, 15 months) over what the eGauge replay gave for the same plant
# (2022-2026 months): punta 66.6 / 61.3 kW, valle 68.3 / 62.1, noche 55.8 / 54.3. The meter's peaks run higher than the eGauge's, so every
# demand reading of that plant is raised by this ratio. Oscar, 2026-12: "sí, sube la demanda".
BILLED_DEMAND_FACTOR = {"mar-profundo-planta-actual": {"punta": 1.087, "valle": 1.100, "noche": 1.027}}


def peak_uplift(site_id: str | None) -> dict[str, float]:
    """Per period, the factor that turns an hourly monthly maximum into the billed demand: the plant's measured (highest 15-minute reading) /
    (highest hourly mean), averaged over its months, times `BILLED_DEMAND_FACTOR` when real bills exist for the plant. 1.0 without data."""
    from calculations import industrial_profiles as ip

    flat = {p: 1.0 for p in PERIODS}
    m, pk = ip.get_hourly(site_id), ip.get_peak(site_id)
    if m is None or pk is None:
        return flat
    pk = pk.reindex(m.index)
    ok = m.notna().values & pk.notna().values
    loc = pd.DatetimeIndex(m.index[ok] + pd.Timedelta(hours=LOCAL_UTC_OFFSET_H))
    df = pd.DataFrame({"m": m.values[ok], "p": pk.values[ok], "ym": loc.tz_localize(None).to_period("M")})
    out = {}
    for name, mask in demand_masks(loc.hour.values, loc.weekday.values).items():
        g = df[mask].groupby("ym").agg(m=("m", "max"), p=("p", "max"))
        g = g[g.m > 0]
        out[name] = float((g.p / g.m).mean()) if len(g) else 1.0
    for name, k in BILLED_DEMAND_FACTOR.get(site_id, {}).items():
        out[name] *= k
    return out


def monthly_bills(local_index: pd.DatetimeIndex, net_kw: np.ndarray, counted: np.ndarray, rates: dict[str, dict],
                  uplift: dict[str, float] | None = None) -> dict:
    """Average monthly bill (₡) of an hourly load `net_kw` (kW, one value per hour of `local_index`, local clock), over the hours flagged
    `counted`. Returns {"energy", "demand", "total", "kwh", "kw": {period: mean monthly max kW}}."""
    uplift = uplift or {p: 1.0 for p in PERIODS}
    hour, wk = local_index.hour.values, local_index.weekday.values
    w = energy_weights()
    masks = demand_masks(hour, wk)
    ym = local_index.tz_localize(None).to_period("M") if local_index.tz is not None else local_index.to_period("M")
    data = {"ym": ym, "c": counted, "kwh": net_kw}
    for p in PERIODS:
        data[f"e_{p}"] = net_kw * w[p][hour]
        data[f"d_{p}"] = np.where(masks[p], net_kw, 0.0)
    df = pd.DataFrame(data)
    df = df[df["c"]]
    agg = {"kwh": "sum", **{f"e_{p}": "sum" for p in PERIODS}, **{f"d_{p}": "max" for p in PERIODS}}
    g = df.groupby("ym").agg(agg)
    energy = sum(g[f"e_{p}"] * rates[p]["energy"] for p in PERIODS)
    demand = sum(g[f"d_{p}"] * uplift.get(p, 1.0) * rates[p]["demand"] for p in PERIODS)
    return {"energy": float(energy.mean()), "demand": float(demand.mean()), "total": float((energy + demand).mean()), "kwh": float(g["kwh"].mean()),
            "kw": {p: float((g[f"d_{p}"] * uplift.get(p, 1.0)).mean()) for p in PERIODS}}


def unit_rate_crc_per_kwh(site_id: str | None, rates: dict[str, dict]) -> float | None:
    """What the measured plant's own load shape costs per kWh (energy + demand by period), so a month's kWh can be priced without an hourly
    series: the Consumo step's monthly bills and any kWh-only estimate. None without data."""
    from calculations import industrial_profiles as ip

    m = ip.get_hourly(site_id)
    if m is None:
        return None
    m = m.dropna()
    if len(m) < 24 * 365:
        return None
    local = pd.DatetimeIndex(m.index + pd.Timedelta(hours=LOCAL_UTC_OFFSET_H))
    b = monthly_bills(local, m.values, np.ones(len(m), dtype=bool), rates, peak_uplift(site_id))
    return b["total"] / b["kwh"] if b["kwh"] > 0 else None
