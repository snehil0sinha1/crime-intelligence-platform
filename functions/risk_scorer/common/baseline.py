"""Calendar-aware trend baseline and z-score alerting.

An alert means "anomalous GIVEN the calendar": the expected count for a week
is trailing_mean x festival_factor x election_factor x monsoon_factor, where
the factors are ratio estimates learned from that series' own history.
"""
from __future__ import annotations

import math
from datetime import date, timedelta

FESTIVAL_WINDOWS = [(1, 14, 1), (4, 9, 2), (9, 7, 2), (10, 12, 4), (11, 1, 3), (12, 31, 1)]
ELECTION_WINDOWS = [(2023, 5, 10, 14), (2024, 4, 26, 21)]
MONSOON_MONTHS = (6, 7, 8, 9)


def week_flags(week_start: date) -> dict:
    """Binary calendar features for the 7-day window starting week_start."""
    days = [week_start + timedelta(days=i) for i in range(7)]
    fest = any(abs((date(d.year, m, dd) - d).days) <= span
               for d in days for (m, dd, span) in FESTIVAL_WINDOWS)
    elec = any(0 <= (d - date(y, m, dd)).days <= span
               for d in days for (y, m, dd, span) in ELECTION_WINDOWS)
    mons = any(d.month in MONSOON_MONTHS for d in days)
    return {"festival": fest, "election": elec, "monsoon": mons}


def calendar_factors(history: list[tuple[date, int]]) -> dict:
    """Ratio estimate per calendar flag: mean(count | flag) / mean(count | !flag).
    Transparent, explainable, and robust with small history. Clamped to [0.5, 3]."""
    factors = {}
    for flag in ("festival", "election", "monsoon"):
        on = [c for (ws, c) in history if week_flags(ws)[flag]]
        off = [c for (ws, c) in history if not week_flags(ws)[flag]]
        if on and off and sum(off) > 0:
            f = (sum(on) / len(on)) / (sum(off) / len(off))
            factors[flag] = min(max(f, 0.5), 3.0)
        else:
            factors[flag] = 1.0
    return factors


def evaluate_week(history: list[tuple[date, int]], current_week: tuple[date, int],
                  trailing: int = 12, threshold: float = 2.5) -> dict:
    """Return {'alert': bool, 'z': float, 'expected': float, 'observed': int, ...}."""
    ws, observed = current_week
    tail = [c for (_, c) in history[-trailing:]]
    if len(tail) < 4:
        return {"alert": False, "reason": "INSUFFICIENT_HISTORY"}
    mean = sum(tail) / len(tail)
    factors = calendar_factors(history)
    flags = week_flags(ws)
    expected = mean
    for flag, on in flags.items():
        if on:
            expected *= factors[flag]
    # Poisson-ish variance floor keeps low-count series from false-alerting.
    sd = max(math.sqrt(max(expected, 1.0)),
             (sum((c - mean) ** 2 for c in tail) / max(len(tail) - 1, 1)) ** 0.5)
    z = (observed - expected) / sd if sd > 0 else 0.0
    return {"alert": z >= threshold, "z": round(z, 2), "expected": round(expected, 1),
            "observed": observed, "flags": {k: v for k, v in flags.items() if v},
            "factors": {k: round(v, 2) for k, v in factors.items()}}
