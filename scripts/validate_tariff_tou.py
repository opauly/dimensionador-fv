"""Checks of the time-of-use tariff (CNFL T-MT, migration 072): the period maths, the DB row, and the hourly bill with and without solar.

    python3 scripts/validate_tariff_tou.py

Needs the live catalog (Supabase) and the eGauge reference plant. No AI calls.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

from calculations import tariff_tou as tou  # noqa: E402
from calculations.tariff_calculator import estimate_bill_crc  # noqa: E402

fails: list[str] = []


def check(name, got, want=True):
    ok = got == want
    print(("PASS " if ok else "FAIL ") + f"{name}: got {got!r}" + ("" if ok else f", want {want!r}"))
    if not ok:
        fails.append(name)


w = tou.energy_weights()
check("every hour belongs fully to some period", bool(np.allclose(sum(w.values()), 1.0)))
check("punta has 2 + 2 whole hours plus two half slots", (w["punta"].sum(), w["valle"].sum(), w["noche"].sum()), (5.0, 9.0, 10.0))

# a flat 100 kW load over 2 months: energy by period weights, demand = 100 kW x each period's rate
rates = {"punta": {"energy": 50.0, "demand": 8000.0}, "valle": {"energy": 25.0, "demand": 6000.0}, "noche": {"energy": 18.0, "demand": 4000.0}}
idx = pd.date_range("2026-01-01", "2026-02-28 23:00", freq="1h")
load = np.full(len(idx), 100.0)
b = tou.monthly_bills(idx, load, np.ones(len(idx), dtype=bool), rates)
hours_month = len(idx) / 2.0
check("flat load: demand is 100 kW in every period", {p: round(v) for p, v in b["kw"].items()}, {"punta": 100, "valle": 100, "noche": 100})
check("flat load: demand charge = 100 kW x (8000 + 6000 + 4000)", round(b["demand"]), 1_800_000)
want_energy = 100.0 * hours_month * (5 / 24 * 50 + 9 / 24 * 25 + 10 / 24 * 18)
check("flat load: energy charge follows the hours of each period", round(b["energy"] / want_energy, 2), 1.0)

# solar only takes energy off the daytime hours; a midday-only offset leaves the evening (punta 17:31-20:00) and night demand untouched
hour = idx.hour.values
solar = np.where((hour >= 8) & (hour <= 15), 60.0, 0.0)
a = tou.monthly_bills(idx, load - solar, np.ones(len(idx), dtype=bool), rates)
check("solar lowers the energy charge", a["energy"] < b["energy"])
check("solar leaves the night demand alone", round(a["kw"]["noche"]), 100)
check("the bill falls less in demand than in energy", (b["demand"] - a["demand"]) / b["demand"] < (b["energy"] - a["energy"]) / b["energy"])

# the kWh-only estimator honours a time-of-use unit rate
check("estimate_bill_crc prices a month at the time-of-use unit rate", estimate_bill_crc(10_000, {"tou_crc_per_kwh": 70.5, "tiers": []}), 705_000)
check("a tariff without it is unchanged", estimate_bill_crc(100, {"access_charge_crc": 10, "tiers": [{"from_kwh": 0, "to_kwh": None, "rate_crc": 2.0, "is_fixed": False, "sort_order": 0}]}), 210)

# the catalog row (migration 072) and the real plant
from database.supabase_client import get_client  # noqa: E402
from database.tariffs_db import get_tariff_periods  # noqa: E402

row = get_client().table("tariff_types").select("id, code, sector").eq("code", "T-MT").execute().data
check("T-MT is in the catalog (industrial)", [(r["code"], r["sector"]) for r in row], [("T-MT", "industrial")])
rt = tou.rates_from_rows(get_tariff_periods(row[0]["id"])) if row else None
check("T-MT has the CNFL 2026 prices", rt and (rt["punta"]["energy"], rt["valle"]["demand"], rt["noche"]["energy"]), (50.14, 6255.43, 18.05))

site = "mar-profundo-planta-actual"
unit = tou.unit_rate_crc_per_kwh(site, rt) if rt else None
check("the measured plant costs about ₡60-80 per kWh on T-MT (energy + demand)", unit is not None and 60 < unit < 80)
up = tou.peak_uplift(site)
check("15-minute peaks are a few % above the hourly means", all(1.0 <= v <= 1.3 for v in up.values()))

from webapp.wizard_steps import sim_check  # noqa: E402

blob = {"site": {"lat": 10.0, "lon": -84.26}, "consumption": {"avg_kwh": 54258},
        "utility": {"service_phases": "3", "service_v_ll": 208, "profile_site_id": site, "tariff_type_id": row[0]["id"]}}
r0 = sim_check.grid_zero_bills(blob, 150.0, 135.0, rt)
check("the hourly replay returns both bills", bool(r0) and r0["bill_after"] < r0["bill_before"])
check("solar saves 15-30 % of a T-MT bill, mostly energy", bool(r0) and 0.15 < 1 - r0["bill_after"] / r0["bill_before"] < 0.30)
check("demand is more than half of the T-MT bill", bool(r0) and r0["demand_before"] / r0["bill_before"] > 0.5)
check("single-phase drafts get no time-of-use rates", sim_check.tou_rates({**blob, "utility": {"tariff_type_id": row[0]["id"]}}), None)

print("\nALL PASS" if not fails else "\nFAILED: " + ", ".join(fails))
sys.exit(1 if fails else 0)
