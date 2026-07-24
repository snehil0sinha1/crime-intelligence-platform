"""End-to-end LOCAL pipeline test.

Runs the exact function code (ingest -> gold -> graph -> intelligence ->
scorecard) against a generated dataset, using MockApp: an in-memory stand-in
for the Catalyst SDK covering the ZCQL subset the pipeline uses. This proves
the intelligence math on real data before any Catalyst deployment.

Usage: python3 tests/test_pipeline_local.py <dataset_dir>
"""
from __future__ import annotations

import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from functions.ingest_validate import logic as f_ingest
from functions.build_gold import logic as f_gold
from functions.build_graph import logic as f_graph
from functions.intelligence import logic as f_intel
from functions.scorecard import logic as f_score

_SEL = re.compile(
    r"SELECT\s+(?P<cols>.+?)\s+FROM\s+(?P<table>\w+)"
    r"(?:\s+WHERE\s+(?P<where>.+?))?(?:\s+LIMIT\s+(?P<off>\d+),\s*(?P<n>\d+))?$",
    re.I | re.S)


class _Table:
    def __init__(self, store: dict, name: str):
        self.store, self.name = store, name

    def insert_rows(self, rows):
        bucket = self.store.setdefault(self.name, [])
        for r in rows:
            r = dict(r)
            r["ROWID"] = len(bucket) + 1
            bucket.append(r)

    def delete_rows(self, rowids):
        ids = set(rowids)
        self.store[self.name] = [r for r in self.store.get(self.name, [])
                                 if r["ROWID"] not in ids]


class _ZCQL:
    def __init__(self, store: dict):
        self.store = store

    def execute_query(self, q: str):
        m = _SEL.match(q.strip())
        assert m, f"mock ZCQL cannot parse: {q}"
        rows = list(self.store.get(m["table"], []))
        if m["where"]:
            conds = [c.strip() for c in re.split(r"\s+OR\s+", m["where"], flags=re.I)]
            def match(r):
                for c in conds:
                    col, val = [x.strip().strip("'") for x in c.split("=", 1)]
                    if str(r.get(col)) == val:
                        return True
                return False
            rows = [r for r in rows if match(r)]
        cols = [c.strip() for c in m["cols"].split(",")]
        if cols != ["*"]:
            rows = [{c: r.get(c) for c in cols} for r in rows]
        if m["off"]:
            off, n = int(m["off"]) - 1, int(m["n"])
            rows = rows[off:off + n]
        return [{m["table"]: r} for r in rows]


class _Bucket:
    def __init__(self, path: str):
        self.path = path

    def get_object(self, key: str) -> bytes:
        with open(os.path.join(self.path, key), "rb") as f:
            return f.read()


class MockApp:
    def __init__(self, dataset_dir: str):
        self.store: dict = {}
        self._bucket = _Bucket(dataset_dir)

    def datastore(self):
        return type("DS", (), {"table": lambda _s, n, s=self.store: _Table(s, n)})()

    def zcql(self):
        return _ZCQL(self.store)

    def stratus(self):
        return type("St", (), {"bucket": lambda _s, _n, b=self._bucket: b})()


def run(dataset_dir: str) -> None:
    app = MockApp(dataset_dir)
    objects = [f for f in os.listdir(dataset_dir) if f.endswith(".csv")]

    r1 = f_ingest.run(app, {"objects": objects, "batch_id": "e2e-test"})
    print("ingest:", {k: v for k, v in r1["rows"].items()
                      if k in ("CaseMaster", "Quarantine", "Accused")})
    assert r1["rows"]["Quarantine"] > 0, "dirty rows should be quarantined"

    print("gold:  ", f_gold.run(app, {}))
    print("graph: ", f_graph.run(app, {}))
    r4 = f_intel.run(app, {"as_of": "2026-06-30"})
    print("intel: ", r4)
    assert r4["hotspots"] > 0 and r4["serial_gaps"] > 0

    r5 = f_score.run(app, {})
    print("score: ", r5["scorecard"])
    by = {s["Signal"]: s for s in r5["scorecard"]}
    if by["serial_gaps"]["Planted"]:
        assert by["serial_gaps"]["Detected"] == by["serial_gaps"]["Planted"], \
            "serial-gap recall must be 100% of planted gaps"
    assert by["hotspots"]["Detected"] >= by["hotspots"]["Planted"] * 0.5, \
        f"hotspot recall below 50%: {by['hotspots']}"
    print("\nEND-TO-END PIPELINE: PASS")


if __name__ == "__main__":
    run(sys.argv[1] if len(sys.argv) > 1 else "output")
