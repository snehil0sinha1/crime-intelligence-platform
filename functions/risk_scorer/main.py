"""FUNCTION 8 — risk_scorer
Catalyst component: Job Function. Target of its own monthly Job Scheduling
cron (separate from pipeline_orchestrator's nightly one -- this only needs
to run once a month).

Reads the latest AggCrimeStats per PoliceStationID x CrimeHeadID, asks the
deployed QuickML model for next month's risk tier, writes RiskScore.
"""
from __future__ import annotations

from datetime import date

from common.db import zcql_all, insert_rows, truncate, log_step



# From Catalyst console -> QuickML -> your pipeline's published endpoint.
ENDPOINT_KEY = "7a4ac9fe34a3f539f1b92d4d0a83450911cc29dd4e27994ed6f7de6807b8e6b5407e479b5598aa09425c63ea67ee1beb"
import os
os.environ['X_ZOHO_CATALYST_ORG_ID'] = os.getenv('X_ZOHO_CATALYST_ORG_ID') or '60078178877'

def _head_for_subhead(app) -> dict[int, int]:
    return {r["CrimeSubHeadID"]: r["CrimeHeadID"]
            for r in zcql_all(app, "SELECT CrimeSubHeadID, CrimeHeadID FROM CrimeSubHead")}


def run(app, payload: dict) -> dict:
    import zcatalyst_sdk

    head_of = _head_for_subhead(app)
    quickml = app.quick_ml()

    # Latest known month's total CaseCount per (station, head)
    latest = {}
    for row in zcql_all(
        app,
        "SELECT PoliceStationID, CrimeSubHeadID, CrimeMonth, CaseCount FROM AggCrimeStats"
    ):
        head = head_of.get(row["CrimeSubHeadID"])
        if head is None:
            continue

        key = (row["PoliceStationID"], head)
        month = row["CrimeMonth"]
        count = int(row["CaseCount"])

        if key not in latest or month > latest[key][0]:
            latest[key] = (month, count)
        elif month == latest[key][0]:
            latest[key] = (month, latest[key][1] + count)

    print(f"Total prediction requests: {len(latest)}")

    next_month_num = (date.today().month % 12) + 1

    truncate(app, "RiskScore")

    scores = []
    failures = 0
    success = 0
    batch_size = 100

    for idx, ((station, head), (_month, count)) in enumerate(latest.items(), start=1):

        # Retry once
        for attempt in range(2):
            try:
                result = quickml.predict(
                    ENDPOINT_KEY,
                    {
                        "PoliceStationID": str(station),
                        "CrimeHeadID": str(head),
                        "CaseCount": str(count),
                        "MonthOfYear": str(next_month_num),
                        "RMonth": str(_month),
                    },
                )

                tier = result["result"][0]
                probability = result["likelihood_score"][0]

                scores.append(
                    {
                        "PoliceStationID": station,
                        "CrimeHeadID": head,
                        "Horizon": "1M",
                        "Tier": tier,
                        "Probability": probability,
                    }
                )

                success += 1
                break

            except Exception as exc:
                if attempt == 0:
                    print(
                        f"Retrying station={station}, head={head} after error: {exc}"
                    )

                    # Refresh Catalyst client/token
                    app = zcatalyst_sdk.initialize()
                    quickml = app.quick_ml()
                    continue

                failures += 1
                print(f"Prediction failed station={station} head={head}: {exc}")

        # Write every 100 predictions
        if len(scores) >= batch_size:
            insert_rows(app, "RiskScore", scores)
            print(f"Inserted {len(scores)} rows ({success} successful)")
            scores.clear()

    # Write remaining rows
    if scores:
        insert_rows(app, "RiskScore", scores)

    total_rows = success

    log_step(
        app,
        "risk_scorer",
        len(latest),
        total_rows,
        status="OK" if failures == 0 else f"OK ({failures} failed)",
    )

    return {
        "status": "ok",
        "rows": total_rows,
        "failures": failures,
    }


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
