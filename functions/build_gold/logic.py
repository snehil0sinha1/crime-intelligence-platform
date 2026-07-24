"""FUNCTION 2 — build_gold
Catalyst component: Job Function (Python), step 2 of the pipeline Circuit,
scheduled nightly via Job Scheduling.

Builds gold marts from silver via ZCQL aggregation:
  AggCrimeStats   district x station x sub-head x month case counts
  AggOfficerStats IO-level chargesheet outcomes (severity-normalised in the API)
Idempotent: marts are truncated and rebuilt each run.
"""
from __future__ import annotations

from collections import Counter

from common.db import insert_rows, log_step, truncate, zcql_all


def run(app, payload: dict) -> dict:
    # ---- AggCrimeStats -----------------------------------------------------
    truncate(app, "AggCrimeStats")
    counts: Counter = Counter()
    q = ("SELECT PoliceStationID, ParsedDistrict, CrimeMinorHeadID, "
         "CrimeRegisteredDate FROM CaseMaster")
    n_in = 0
    for r in zcql_all(app, q):
        n_in += 1
        CrimeMonth = str(r["CrimeRegisteredDate"])[:7]          # YYYY-MM
        counts[(r["ParsedDistrict"], r["PoliceStationID"],
                r["CrimeMinorHeadID"], CrimeMonth)] += 1
    rows = [{"DistrictID": d, "PoliceStationID": s, "CrimeSubHeadID": c,
             "CrimeMonth": m, "CaseCount": n} for (d, s, c, m), n in counts.items()]
    n_stats = insert_rows(app, "AggCrimeStats", rows)
    log_step(app, "build_gold.agg_crime_stats", n_in, n_stats)

    # ---- AggOfficerStats ---------------------------------------------------
    truncate(app, "AggOfficerStats")
    officer: dict = {}
    for r in zcql_all(app, "SELECT PolicePersonID, cstype FROM ChargesheetDetails"):
        o = officer.setdefault(r["PolicePersonID"], Counter())
        o[str(r["cstype"]).strip().upper()] += 1
    rows = []
    for pid, c in officer.items():
        total = sum(c.values())
        rows.append({"PolicePersonID": pid, "TotalFinalReports": total,
                     "ChargesheetCount": c.get("A", 0),
                     "FalseCaseCount": c.get("B", 0),
                     "UndetectedCount": c.get("C", 0),
                     "ChargesheetRate": round(c.get("A", 0) / total, 3)})
    n_off = insert_rows(app, "AggOfficerStats", rows)
    log_step(app, "build_gold.agg_officer_stats", len(officer), n_off)
    return {"status": "ok", "AggCrimeStats": n_stats, "AggOfficerStats": n_off}