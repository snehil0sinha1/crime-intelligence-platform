"""FUNCTION 1 — ingest_validate
Catalyst component: Event Function (Python). Wired to the ingest_on_upload
Signals rule on Stratus object-upload (DEPLOYMENT_GUIDE.md §5), and also the
target pipeline_orchestrator calls directly for the nightly batch (§6).

Kept as a single file (helpers + run() + handler() together) rather than a
main.py/logic.py split: pipeline_orchestrator's steps/ bundling copies each
step's main.py verbatim and expects run() reachable directly from it
(pipeline_orchestrator's own logic.py calls steps.<name>.run(...)). A
separate logic.py here would also collide -- the orchestrator's OWN
business-logic file is itself named logic.py and gets imported the same
bare way (`from logic import run`) by its own main.py. Whichever "logic"
module Python imports first wins the sys.modules cache, so splitting this
function the same way risks silently calling the orchestrator's run()
instead of this one's.

Reads raw CSVs from the Stratus bucket (bronze zone), runs 3-tier validation,
conforms rows (CrimeNo decode, geohash, person hashing), writes silver
tables, routes failures to Quarantine with machine-readable reason codes.
"""
from __future__ import annotations

import csv
import io
import os

import zcatalyst_sdk

from common import crimeno, geo, hashing
from common.db import insert_rows, log_step

BUCKET = os.environ.get("RAW_BUCKET", "raw-data")
STRATUS_UPLOAD_EVENT = "stratus_object_uploaded"

PASSTHROUGH = ["ComplainantDetails", "Victim", "ActSectionAssociation",
               "ArrestSurrender", "ChargesheetDetails"]
REFERENCE = ["State", "District", "Unit", "UnitType", "Rank", "Designation",
             "Employee", "Court", "CaseCategory", "GravityOffence",
             "CaseStatusMaster", "OccupationMaster", "ReligionMaster",
             "CasteMaster", "Act", "Section", "CrimeHead", "CrimeSubHead",
             "CrimeHeadActSection"]


# ----------------------------------------------------------------------
# Helpers
# ----------------------------------------------------------------------

def _read_csv(app, key: str) -> list[dict]:
    obj = app.stratus().bucket(BUCKET).get_object(key)
    data = obj.get_content() if hasattr(obj, "get_content") else obj
    text = data.decode("utf-8") if isinstance(data, (bytes, bytearray)) else str(data)
    return list(csv.DictReader(io.StringIO(text)))


def _discover_objects(app) -> list[str]:
    """List every .csv at the bucket root. Only used when the caller doesn't
    supply "objects" at all -- the nightly / no-Signals catch-all path
    (DEPLOYMENT_GUIDE.md §5, §6). Real Signals invocations always pass an
    explicit "objects" list from handler() below, so this never fires on the
    per-upload path and can't cause repeat ingestion there.

    If you're running Signals for real-time ingestion AND the nightly cron,
    pass skip: ["ingest_validate"] in the cron's job params so this step
    doesn't re-discover and re-insert everything Signals already ingested
    earlier that day.
    """
    keys: list[str] = []
    bucket = app.stratus().bucket(BUCKET)
    token = None
    while True:
        resp = (bucket.list_paged_objects(max_keys=1000, continuation_token=token)
                if token else bucket.list_paged_objects(max_keys=1000))
        for obj in resp["contents"]:
            details = obj.to_dict()
            if details["key_type"] == "file" and details["key"].endswith(".csv"):
                keys.append(details["key"])
        if not resp["truncated"]:
            break
        token = resp["next_continuation_token"]
    return keys


def _validate_case(row: dict, batch_id: str) -> tuple[dict | None, list[str]]:
    """Semantic validation + conforming for one CaseMaster row."""
    reasons: list[str] = []
    decoded = crimeno.decode(row.get("CrimeNo", ""))
    reasons += crimeno.cross_check(decoded, row)
    try:
        lat, lon = float(row["latitude"]), float(row["longitude"])
        if not geo.in_karnataka(lat, lon):
            reasons.append("COORDS_OUT_OF_STATE")
    except (KeyError, ValueError):
        lat = lon = None
        reasons.append("COORDS_MISSING")
    if str(row.get("IncidentFromDate", "")) > str(row.get("IncidentToDate", "")):
        reasons.append("DATE_ORDER_VIOLATION")
    if reasons:
        return None, reasons
    hour = int(str(row["IncidentFromDate"])[11:13] or 0)
    out = dict(row)
    out.update({
        "ParsedDistrict": decoded["district"], "ParsedSerial": decoded["serial"],
        "ParsedYear": decoded["year"], "Geohash6": geo.geohash(lat, lon),
        "HourBand": geo.hour_band(hour), "IngestBatchID": batch_id,
    })
    return out, []


# ----------------------------------------------------------------------
# Core entry point -- called directly by pipeline_orchestrator's
# _load_step("ingest_validate").run(app, step_payload), and by handler()
# below for real-time Signals invocations.
# ----------------------------------------------------------------------

def run(app, payload: dict) -> dict:
    """
    payload = {"objects": [...], "batch_id": "..."}

    If "objects" is present (even as an empty list), only those keys are
    processed -- the real-time Signals path (exactly one key per call) and
    any caller that wants precise control over what's ingested.

    If "objects" is absent entirely, every .csv currently in the bucket is
    discovered and processed -- the nightly/no-Signals path, where
    pipeline_orchestrator only supplies {"batch_id": "nightly"}.
    """
    batch_id = payload.get("batch_id", "manual")
    if "objects" in payload:
        objects = payload["objects"]
    else:
        objects = _discover_objects(app)
        print(f"No objects supplied -- discovered {len(objects)} CSV(s): {objects}")

    summary: dict = {}
    print(f"Processing batch {batch_id!r}: {len(objects)} object(s) -> {objects}")

    # ------------------------------------------------------------------
    # Reference (dimension) tables — must land before CaseMaster/children
    # ------------------------------------------------------------------
    for table in REFERENCE:
        key = f"{table}.csv"
        if key in objects:
            rows = _read_csv(app, key)
            print(f"{table}: {len(rows)} rows")
            summary[table] = insert_rows(app, table, rows)

    # ------------------------------------------------------------------
    # CaseMaster
    # ------------------------------------------------------------------
    if "CaseMaster.csv" in objects:
        raw = _read_csv(app, "CaseMaster.csv")
        print(f"CaseMaster.csv rows read = {len(raw)}")

        clean, quarantined = [], []
        for row in raw:
            ok, reasons = _validate_case(row, batch_id)
            if ok:
                clean.append(ok)
            else:
                quarantined.append({
                    "SourceTable": "CaseMaster",
                    "SourceKey": row.get("CrimeNo", ""),
                    "ReasonCodes": ";".join(reasons),
                    "IngestBatchID": batch_id,
                })

        print(f"Clean rows = {len(clean)}")
        print(f"Rejected rows = {len(quarantined)}")

        summary["CaseMaster"] = insert_rows(app, "CaseMaster", clean)
        summary["Quarantine"] = insert_rows(app, "Quarantine", quarantined)
        log_step(app, "ingest_case_master", len(raw), len(clean))

    # ------------------------------------------------------------------
    # Accused — person hashing at ingest
    # ------------------------------------------------------------------
    if "Accused.csv" in objects:
        rows = _read_csv(app, "Accused.csv")
        print(f"Accused rows = {len(rows)}")
        for r in rows:
            r["PersonHash"] = hashing.person_hash(
                r.get("AccusedName", ""), r.get("AgeYear"), r.get("GenderID", ""))
        summary["Accused"] = insert_rows(app, "Accused", rows)

    # ------------------------------------------------------------------
    # Passthrough tables
    # ------------------------------------------------------------------
    for table in PASSTHROUGH:
        key = f"{table}.csv"
        if key in objects:
            rows = _read_csv(app, key)
            print(f"{table}: {len(rows)} rows")
            summary[table] = insert_rows(app, table, rows)

    print(summary)
    return {"status": "ok", "batch_id": batch_id, "rows": summary}


# ----------------------------------------------------------------------
# Catalyst Event Function entry point -- only reached via the real
# ingest_on_upload Signals trigger. pipeline_orchestrator never goes
# through this; it calls run() above directly.
# ----------------------------------------------------------------------

def handler(event, context):
    app = zcatalyst_sdk.initialize()
    try:
        payload = _to_run_payload(event.get_raw_data())
        result = run(app, payload)
        print(result)
        context.close_with_success()
    except Exception:
        context.close_with_failure()
        raise


def _to_run_payload(raw: dict) -> dict:
    """Normalize a Signals event body into {"objects": [...], "batch_id": ...}.
    Always sets "objects" explicitly (even to []) so run() never falls into
    its bucket-discovery branch for a real-time, per-object invocation."""
    if "objects" in raw or "batch_id" in raw:
        return raw  # already in the shape run() wants

    events = raw.get("events") or []
    if not events:
        return {"objects": [], "batch_id": raw.get("rule_id", "unknown")}

    ev = events[0]
    api_name = ev.get("event_config", {}).get("api_name", "")
    if api_name != STRATUS_UPLOAD_EVENT:
        return {"objects": [], "batch_id": raw.get("rule_id", "unknown")}

    key = ev["data"]["object_key"]
    event_id = ev.get("id", raw.get("rule_id", "evt"))
    return {"objects": [key], "batch_id": f"signals:{event_id}"}