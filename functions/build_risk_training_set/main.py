"""FUNCTION — build_risk_training_set
Catalyst component: Job Function, run manually / periodically (NOT part of
the nightly pipeline_orchestrator run — this feeds QuickML training, not
the live dashboard).

Rolls AggCrimeStats (grain: district x station x sub-head x month) up to
PoliceStationID x CrimeHeadID x Month, then reshapes each station/head's
monthly series into (this month's count -> next month's tier) pairs. Tier
thresholds are computed PER CrimeHeadID -- "high" for pickpocketing and
"high" for homicide are different scales, so a single global tercile would
let high-frequency crime types dominate and rare ones would never reach
"high".

Re-run this whenever you want to refresh the training set (e.g. monthly,
before retraining in the QuickML console) -- it truncates and rebuilds.
"""
from __future__ import annotations

from collections import defaultdict

from common.db import zcql_all, insert_rows, truncate, log_step


def _head_for_subhead(app) -> dict[int, int]:
    return {r["CrimeSubHeadID"]: r["CrimeHeadID"]
            for r in zcql_all(app, "SELECT CrimeSubHeadID, CrimeHeadID FROM CrimeSubHead")}


def _tercile_cuts(values: list[int]) -> tuple[int, int]:
    s = sorted(values)
    n = len(s)
    return s[n // 3], s[(2 * n) // 3]


def run(app, payload: dict) -> dict:
    head_of = _head_for_subhead(app)

    # (PoliceStationID, CrimeHeadID) -> {Month: CaseCount}
    series: dict[tuple[int, int], dict[str, int]] = defaultdict(dict)
    for row in zcql_all(app, "SELECT PoliceStationID, CrimeSubHeadID, CrimeMonth, CaseCount FROM AggCrimeStats"):
        head = head_of.get(row["CrimeSubHeadID"])
        if head is None:
            continue
        key = (row["PoliceStationID"], head)
        month = row["CrimeMonth"]
        series[key][month] = series[key].get(month, 0) + int(row["CaseCount"])

    # Per-CrimeHeadID tercile thresholds, computed once over every known month.
    by_head: dict[int, list[int]] = defaultdict(list)
    for (_station, head), months in series.items():
        by_head[head].extend(months.values())
    thresholds = {h: _tercile_cuts(v) for h, v in by_head.items() if len(v) >= 3}

    def tier(head: int, count: int) -> str | None:
        cut = thresholds.get(head)
        if not cut:
            return None
        lo, hi = cut
        return "low" if count <= lo else "high" if count > hi else "medium"

    training_rows = []
    for (station, head), months in series.items():
        ordered = sorted(months.items())  # chronological [(month, count), ...]
        for i in range(len(ordered) - 1):
            this_month, this_count = ordered[i]
            next_month, next_count = ordered[i + 1]
            label = tier(head, next_count)
            if label is None:
                continue
            training_rows.append({
                "PoliceStationID": station,
                "CrimeHeadID": head,
                "RMonth": this_month,
                "CaseCount": this_count,
                "MonthOfYear": int(next_month.split("-")[1]),
                "NextMonthTier": label,
            })

    truncate(app, "RiskTrainingSet")
    n = insert_rows(app, "RiskTrainingSet", training_rows)
    log_step(app, "build_risk_training_set", len(training_rows), n)
    return {"status": "ok", "rows": n}

import zcatalyst_sdk

# keep your existing run() function above


def handler(job_details, context):
    """
    Job Function entry point.
    """

    app = zcatalyst_sdk.initialize()

    try:
        payload = job_details.get_all_job_params() or {}

        result = run(app, payload)

        context.close_with_success()

        return result

    except Exception:
        context.close_with_failure()
        raise
