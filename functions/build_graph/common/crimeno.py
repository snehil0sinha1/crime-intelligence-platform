"""CrimeNo composite-key utilities.

Format: 1-digit category + 4-digit district + 4-digit station + 4-digit year
        + 5-digit per-(station, category, year) running serial.
"""
from __future__ import annotations

VALID_CATEGORIES = {1, 3, 4, 8}  # FIR, UDR, PAR, Zero FIR


def decode(crime_no: str) -> dict | None:
    """Decode an 18-char CrimeNo into its components; None if malformed."""
    s = str(crime_no).strip()
    if len(s) != 18 or not s.isdigit():
        return None
    return {
        "category": int(s[0]),
        "district": int(s[1:5]),
        "station": int(s[5:9]),
        "year": int(s[9:13]),
        "serial": int(s[13:18]),
    }


def cross_check(decoded: dict | None, row: dict) -> list[str]:
    """Return reason codes for every mismatch between the decoded CrimeNo
    and the row's FK columns. Empty list = consistent."""
    if decoded is None:
        return ["CRIMENO_MALFORMED"]
    reasons: list[str] = []
    if decoded["category"] not in VALID_CATEGORIES:
        reasons.append("CRIMENO_BAD_CATEGORY")
    if int(row.get("CaseCategoryID", -1)) != decoded["category"]:
        reasons.append("CRIMENO_CATEGORY_MISMATCH")
    if int(row.get("PoliceStationID", -1)) != decoded["station"]:
        reasons.append("CRIMENO_STATION_MISMATCH")
    reg = str(row.get("CrimeRegisteredDate", ""))[:4]
    if reg.isdigit() and int(reg) != decoded["year"]:
        reasons.append("CRIMENO_YEAR_MISMATCH")
    return reasons


def find_serial_gaps(serials: list[int]) -> list[int]:
    """Missing serials in a per-(station, category, year) sequence."""
    if not serials:
        return []
    present = set(serials)
    return [s for s in range(1, max(present) + 1) if s not in present]
