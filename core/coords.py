"""แปลงพิกัด: lat/lon ↔ UTM / MGRS และเลือกโซน UTM ของพื้นที่"""
from __future__ import annotations

import math

import mgrs
from pyproj import CRS, Transformer

_MGRS = mgrs.MGRS()


def utm_epsg(lon: float, lat: float) -> int:
    zone = int(math.floor((lon + 180) / 6)) + 1
    return (32600 if lat >= 0 else 32700) + zone


def to_utm(lon: float, lat: float) -> tuple[int, float, float, int]:
    """คืน (โซน, easting, northing, epsg)"""
    epsg = utm_epsg(lon, lat)
    tr = Transformer.from_crs(4326, epsg, always_xy=True)
    e, n = tr.transform(lon, lat)
    return epsg % 100, e, n, epsg


def to_mgrs(lon: float, lat: float, precision: int = 5) -> str:
    s = _MGRS.toMGRS(lat, lon, MGRSPrecision=precision)
    # จัดรูปแบบให้อ่านง่าย 47Q MU 12345 67890
    gzd, sq, rest = s[:3], s[3:5], s[5:]
    half = len(rest) // 2
    return f"{gzd} {sq} {rest[:half]} {rest[half:]}"


def describe(lon: float, lat: float) -> dict:
    zone, e, n, _ = to_utm(lon, lat)
    hemi = "N" if lat >= 0 else "S"
    return {
        "lat": round(lat, 6),
        "lon": round(lon, 6),
        "latlon": f"{lat:.6f}, {lon:.6f}",
        "utm": f"{zone}{hemi} {e:,.0f}E {n:,.0f}N",
        "mgrs": to_mgrs(lon, lat),
    }


def parse(q: str) -> tuple[float, float]:
    """แปลงข้อความพิกัดที่ผู้ใช้พิมพ์ → (lon, lat)

    รองรับ: "16.7152, 98.5687" | "47 456789 1845678" | "47N 456789E 1845678N" | MGRS "47QMU1234567890"
    """
    import re

    s = q.strip().upper().replace("°", " ")
    nums = re.findall(r"-?\d+(?:\.\d+)?", s)
    # MGRS
    compact = re.sub(r"\s+", "", s)
    if re.fullmatch(r"\d{1,2}[C-X][A-Z]{2}(\d{2}){1,5}", compact):
        lat, lon = _MGRS.toLatLon(compact)
        return float(lon), float(lat)
    # UTM: โซน + E + N
    m = re.fullmatch(r"(\d{1,2})\s*([C-XN]?)\s*[,;\s]\s*(\d{5,7}(?:\.\d+)?)\s*E?\s*[,;\s]\s*(\d{6,8}(?:\.\d+)?)\s*N?", s.replace(",", " ").strip())
    if m:
        zone, band, e, n = int(m.group(1)), m.group(2), float(m.group(3)), float(m.group(4))
        south = band != "" and band < "N" and band != "N"
        epsg = (32700 if south else 32600) + zone
        lon, lat = Transformer.from_crs(epsg, 4326, always_xy=True).transform(e, n)
        return lon, lat
    # lat, lon แบบทศนิยม
    if len(nums) == 2:
        a, b = float(nums[0]), float(nums[1])
        if abs(a) <= 90 and abs(b) <= 180:
            return b, a
        if abs(b) <= 90 and abs(a) <= 180:
            return a, b
    raise ValueError("ไม่เข้าใจรูปแบบพิกัด ตัวอย่าง: 17.8770, 102.7135 หรือ 48 257725 1978062 หรือ 48Q TE 57725 78061")


def transformer(src, dst) -> Transformer:
    return Transformer.from_crs(CRS.from_user_input(src), CRS.from_user_input(dst), always_xy=True)
