"""Geohash encoding + Karnataka bounding-box validation (dependency-free)."""
from __future__ import annotations

_BASE32 = "0123456789bcdefghjkmnpqrstuvwxyz"
KARNATAKA_BBOX = (11.5, 74.0, 18.5, 78.6)  # min_lat, min_lon, max_lat, max_lon


def in_karnataka(lat: float, lon: float) -> bool:
    mn_la, mn_lo, mx_la, mx_lo = KARNATAKA_BBOX
    return mn_la <= lat <= mx_la and mn_lo <= lon <= mx_lo


def geohash(lat: float, lon: float, precision: int = 6) -> str:
    """Standard geohash. Precision 6 ~ 1.2 x 0.6 km cell (beat level)."""
    lat_r, lon_r = [-90.0, 90.0], [-180.0, 180.0]
    bits, ch, even, out = 0, 0, True, []
    while len(out) < precision:
        if even:
            mid = (lon_r[0] + lon_r[1]) / 2
            if lon > mid:
                ch = (ch << 1) | 1
                lon_r[0] = mid
            else:
                ch <<= 1
                lon_r[1] = mid
        else:
            mid = (lat_r[0] + lat_r[1]) / 2
            if lat > mid:
                ch = (ch << 1) | 1
                lat_r[0] = mid
            else:
                ch <<= 1
                lat_r[1] = mid
        even = not even
        bits += 1
        if bits == 5:
            out.append(_BASE32[ch])
            bits, ch = 0, 0
    return "".join(out)


def hour_band(hour: int) -> int:
    """0=night(0-6) 1=morning(6-12) 2=day(12-18) 3=evening(18-24)."""
    return min(int(hour) // 6, 3)
