"""FUNCTION 4 — intelligence
Catalyst component: Job Function (Python), step 4 of the pipeline Circuit.

Statistical intelligence layer (transparent formulas, no ML):
  HotspotCell   geohash6 x hour-band cells where recent counts beat the cell's
                own Poisson baseline
  TrendAlert    calendar-aware weekly z-score alerts per district x sub-head
  SerialGap     missing CrimeNo serials per station/category/year
QuickML risk scoring runs separately (see README section 7) and writes RiskScore.
"""
from __future__ import annotations

import math
from collections import Counter, defaultdict
from datetime import date, timedelta

from common import crimeno
from common.baseline import evaluate_week
from common.db import insert_rows, log_step, truncate, zcql_all

RECENT_WEEKS = 8


def _week_start(d: date) -> date:
    return d - timedelta(days=d.weekday())


def run(app, payload: dict) -> dict:
    today = date.fromisoformat(payload["as_of"]) if payload.get("as_of") else date.today()
    cutoff = today - timedelta(weeks=RECENT_WEEKS)

    cases = list(zcql_all(app, (
        "SELECT CrimeNo, ParsedDistrict, ParsedSerial, ParsedYear, PoliceStationID, "
        "CaseCategoryID, CrimeMinorHeadID, Geohash6, HourBand, CrimeRegisteredDate "
        "FROM CaseMaster")))

    # ---- Hotspots: spatial anomaly — a cell vs its peer cells ---------------
    # A steady high-crime cell never "surges" against its own history, so the
    # correct test is density: observed count in (cell, band) vs the mean count
    # an average active cell carries for that crime type. Poisson z >= 3.
    # Cases carry geohash-6 (for drill-down), but hotspot detection aggregates
    # at geohash-5 (~4.9 km cells): real incident scatter around a hotspot is
    # ~1 km, so a 0.6 km-tall gh6 cell would split the cluster and miss it.
    cell_counts: Counter = Counter()
    sub_totals: Counter = Counter()
    sub_cells: dict = defaultdict(set)
    for r in cases:
        gh5 = str(r["Geohash6"])[:5]
        key = (gh5, int(r["HourBand"]), r["CrimeMinorHeadID"])
        cell_counts[key] += 1
        sub_totals[r["CrimeMinorHeadID"]] += 1
        sub_cells[r["CrimeMinorHeadID"]].add((gh5, int(r["HourBand"])))

    truncate(app, "HotspotCell")
    hot_rows = []
    for (gh, band, sub), obs in cell_counts.items():
        lam = sub_totals[sub] / max(len(sub_cells[sub]), 1)   # mean per active cell
        z = (obs - lam) / math.sqrt(max(lam, 0.5))
        if obs >= 5 and z >= 3.0:                             # significance, not top-N
            hot_rows.append({"GeohashCell": gh, "HourBand": band, "CrimeSubHeadID": sub,
                             "RecentCount": obs, "Expected": round(lam, 1),
                             "Zscore": round(z, 2),
                             "PatrolWindow": ["00-06", "06-12", "12-18", "18-24"][band]})
    print(f"Cases loaded: {len(cases)}")
    print(f"Unique hotspot cells: {len(cell_counts)}")
    print(f"Hotspots generated: {len(hot_rows)}")

    if hot_rows:
        print("Sample hotspot:", hot_rows[0])
    n_hot = insert_rows(app, "HotspotCell", hot_rows)

    

    # ---- Trend alerts: calendar-aware weekly z-scores ------------------------
    weekly: dict = defaultdict(Counter)
    for r in cases:
        d = date.fromisoformat(str(r["CrimeRegisteredDate"])[:10])
        weekly[(r["ParsedDistrict"], r["CrimeMinorHeadID"])][_week_start(d)] += 1

    truncate(app, "TrendAlert")
    alert_rows = []
    this_week = _week_start(today)
    for (district, sub), series in weekly.items():
        all_weeks = sorted((ws, c) for ws, c in series.items() if ws < this_week)
        # Evaluate each of the last RECENT_WEEKS complete weeks against the
        # history strictly before it — the partial current week is never
        # scored (it would always look anomalously LOW).
        for i in range(max(len(all_weeks) - RECENT_WEEKS, 4), len(all_weeks)):
            hist, cur = all_weeks[:i], all_weeks[i]
            res = evaluate_week(hist, cur)
            if res.get("alert"):
                age_weeks = (this_week - cur[0]).days // 7
                alert_rows.append({"DistrictID": district, "CrimeSubHeadID": sub,
                                   "WeekStart": cur[0].isoformat(),
                                   "Zscore": res["z"], "Expected": res["expected"],
                                   "Observed": res["observed"],
                                   "CalendarFlags": ",".join(res["flags"]) or "none",
                                   "Status": "ACTIVE" if age_weeks <= 2 else "RECENT"})
    print(f"Weekly series: {len(weekly)}")
    print(f"Trend alerts generated: {len(alert_rows)}")

    if alert_rows:
        print("Sample alert:", alert_rows[0])
    n_alerts = insert_rows(app, "TrendAlert", alert_rows)

    # ---- Serial continuity audit ---------------------------------------------
    serials: dict = defaultdict(list)
    for r in cases:
        serials[(r["PoliceStationID"], r["CaseCategoryID"], r["ParsedYear"])].append(
            int(r["ParsedSerial"]))
    truncate(app, "SerialGap")
    gap_rows = []
    for (station, cat, year), sl in serials.items():
        for missing in crimeno.find_serial_gaps(sl):
            gap_rows.append({"PoliceStationID": station, "CaseCategoryID": cat,
                             "Year": year, "MissingSerial": missing})
    n_gaps = insert_rows(app, "SerialGap", gap_rows)

    

    

    log_step(app, "intelligence", len(cases), n_hot + n_alerts + n_gaps)
    return {
        "status": "ok",
        "hotspots": n_hot,
        "alerts": n_alerts,
        "serial_gaps": n_gaps
        
    }
