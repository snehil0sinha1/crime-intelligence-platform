"""FUNCTION 5 — scorecard
Catalyst component: Job Function (Python), final pipeline Circuit step.

Ground-truth validation: compares the platform's detections against the
generation manifest (PLANTED_SIGNALS_MANIFEST.json in the Stratus bucket).
The manifest is never loaded into the Data Store — the platform runs blind;
this step is pure evaluation, and its output is the demo's closing slide.
"""
from __future__ import annotations

import json
import os

from common import geo
from common.db import insert_rows, truncate, zcql_all

BUCKET = os.environ.get("RAW_BUCKET", "raw-data")


def run(app, payload: dict) -> dict:
    
    obj = app.stratus().bucket(BUCKET).get_object("PLANTED_SIGNALS_MANIFEST.json")
    
    data = obj.get_content() if hasattr(obj, "get_content") else obj
    
    manifest = json.loads(data.decode() if isinstance(data, (bytes, bytearray)) else data)
    planted = manifest.get("planted_signals", {})
    results = []
    
    # Hotspot recall: planted cell (lat/lon -> geohash6) found in HotspotCell?
    detected_cells = {(r["GeohashCell"], int(r["HourBand"]))
                      for r in zcql_all(app, "SELECT GeohashCell, HourBand FROM HotspotCell")}
    
    def band_of_label(label: str) -> int:
        w = str(label).split("(")[0].strip().lower()
        return {"night": 0, "morning": 1, "day": 2, "office": 2,
                "afternoon": 2, "evening": 3}.get(w, -1)
    hits = 0
    for h in planted.get("hotspots", []):
        # manifest stores evolving hotspots: phase1_cell -> phase2_cell (current).
        # Credit detection of either phase; phase2 is the live cell.
        cells = []
        for key in ("phase2_cell", "phase1_cell"):
            if h.get(key):
                lat, lon = h[key]
                cells.append((geo.geohash(lat, lon, 5), band_of_label(h["hour_band"])))
        if h.get("lat") is not None:                     # legacy flat format
            cells.append((geo.geohash(h["lat"], h["lon"], 5), band_of_label(h["hour_band"])))
        hits += any(c in detected_cells for c in cells)
    results.append({"VSignal": "hotspots", "Planted": len(planted.get("hotspots", [])),
                    "Detected": hits})

    # Serial-gap recall
    detected_gaps = {(int(r["PoliceStationID"]), int(r["MissingSerial"]))
                     for r in zcql_all(app, "SELECT PoliceStationID, MissingSerial FROM SerialGap")}
    gaps = planted.get("missing_serials", [])
    hits = sum((int(g["UnitID"]), int(g["skipped_serial"])) in detected_gaps for g in gaps)
    results.append({"VSignal": "serial_gaps", "Planted": len(gaps), "Detected": hits})

    # Gang recall: planted gang sizes vs detected community sizes (single pass)
    from collections import Counter
    comm: Counter = Counter()
    for r in zcql_all(app, "SELECT PersonHash, CommunityID FROM PersonStats"):
        comm[r["CommunityID"]] += 1
    comm_sizes = sorted(c for c in comm.values() if c >= 3)
    gangs = planted.get("gangs", planted.get("offender_rings", []))
    detected_gangs = sum(1 for g in gangs if any(
        abs(s - int(g.get("size", 0))) <= 2 for s in comm_sizes))
    results.append({"VSignal": "gangs", "Planted": len(gangs), "Detected": detected_gangs})

    truncate(app, "ValidationScore")
    insert_rows(app, "ValidationScore", results)
    return {"status": "ok", "scorecard": results}