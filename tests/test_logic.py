"""Local tests for the pure-logic modules (run anywhere: python3 -m pytest or直接).
These prove the intelligence math before it ever touches Catalyst."""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from datetime import date, timedelta
from common import crimeno, geo, hashing
from common.baseline import evaluate_week
from common.unionfind import UnionFind

def test_crimeno():
    d = crimeno.decode("104430006202600001")
    assert d == {"category": 1, "district": 443, "station": 6, "year": 2026, "serial": 1}
    row = {"CaseCategoryID": 1, "PoliceStationID": 6, "CrimeRegisteredDate": "2026-01-05"}
    assert crimeno.cross_check(d, row) == []
    row["PoliceStationID"] = 7
    assert "CRIMENO_STATION_MISMATCH" in crimeno.cross_check(d, row)
    assert crimeno.find_serial_gaps([1, 2, 4, 5]) == [3]

def test_geo():
    assert geo.in_karnataka(12.97, 77.59) and not geo.in_karnataka(8.5, 70.1)
    gh = geo.geohash(12.9716, 77.5946)
    assert len(gh) == 6 and gh.startswith("tdr")     # Bengaluru cell
    assert geo.hour_band(23) == 3 and geo.hour_band(2) == 0

def test_hashing_variants_merge():
    a = hashing.person_hash("Shivakumar Reddy", 33, "M", salt="s")
    b = hashing.person_hash(" shivkumaar reddy ", 34, "M", salt="s")  # same 5y band 30-34
    assert a == b
    c = hashing.person_hash("Shivakumar Reddy", 51, "M", salt="s")
    assert a != c

def test_union_find():
    uf = UnionFind()
    for a, b in [("a","b"),("b","c"),("x","y")]: uf.union(a,b)
    comps = sorted(len(v) for v in uf.components().values())
    assert comps == [2, 3]

def test_calendar_baseline_suppresses_festival_false_alarm():
    # 30 weeks of history, count 10 normally but 20 on festival weeks
    ws0 = date(2025, 8, 4)
    hist = []
    for i in range(30):
        ws = ws0 + timedelta(weeks=i)
        from common.baseline import week_flags
        hist.append((ws, 20 if week_flags(ws)["festival"] else 10))
    fest_week = date(2025, 10, 13)                    # Dasara window
    res = evaluate_week(hist, (fest_week, 21))
    assert not res["alert"], f"festival week falsely alerted: {res}"
    res2 = evaluate_week(hist, (fest_week, 45))       # genuine spike even for festival
    assert res2["alert"]

if __name__ == "__main__":
    for name, fn in sorted({k: v for k, v in globals().items() if k.startswith("test_")}.items()):
        fn(); print(f"PASS {name}")
