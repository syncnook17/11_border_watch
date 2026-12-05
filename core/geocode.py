"""ค้นหาชื่อสถานที่ → พิกัด (ข้อมูล OpenStreetMap ใช้ได้ฟรี ไม่ต้องมี API key)

- suggest : Photon (komoot) รองรับการค้นหาระหว่างพิมพ์ ใช้แสดงรายการแนะนำ
- search  : Nominatim (ชื่อภาษาไทยครบกว่า) ใช้เมื่อกด Enter / ปุ่ม "ไป" ถ้าไม่ได้ผลจะลอง Photon

เน้นผลในภูมิภาค (ไทย เมียนมา ลาว กัมพูชา มาเลเซีย) แต่ไม่ตัดผลนอกภูมิภาคทิ้ง
ต้องใช้อินเทอร์เน็ต
"""
from __future__ import annotations

import functools

import requests

UA = {"User-Agent": "S.BorderWatch/2.0 (desktop GIS app)"}
TIMEOUT = 8
PHOTON = "https://photon.komoot.io/api/"
NOMINATIM = "https://nominatim.openstreetmap.org/search"
REGION = "th,mm,la,kh,my"
CENTER = (16.7, 98.6)  # ให้ผลใกล้พื้นที่ปฏิบัติงานขึ้นก่อน (แม่สอด จ.ตาก)


def _photon(q: str, limit: int) -> list[dict]:
    r = requests.get(PHOTON, params={"q": q, "limit": limit, "lat": CENTER[0], "lon": CENTER[1]},
                     headers=UA, timeout=TIMEOUT)
    r.raise_for_status()
    out = []
    for f in r.json().get("features", []):
        p = f.get("properties", {})
        lon, lat = f["geometry"]["coordinates"][:2]
        detail = [p.get(k) for k in ("street", "district", "city", "county", "state", "country")]
        ext = p.get("extent")  # [w, n, e, s]
        out.append({
            "name": p.get("name") or p.get("street") or q,
            "detail": ", ".join(dict.fromkeys(d for d in detail if d and d != p.get("name"))),
            "lat": lat, "lon": lon,
            "bbox": [ext[3], ext[0], ext[1], ext[2]] if ext else None,  # [s, w, n, e]
        })
    return out


def _nominatim(q: str, limit: int, region_only: bool) -> list[dict]:
    params = {"q": q, "format": "jsonv2", "limit": limit, "accept-language": "th,en"}
    if region_only:
        params["countrycodes"] = REGION
    r = requests.get(NOMINATIM, params=params, headers=UA, timeout=TIMEOUT)
    r.raise_for_status()
    out = []
    for it in r.json():
        parts = [s.strip() for s in it.get("display_name", "").split(",")]
        bb = it.get("boundingbox")  # [s, n, w, e] (ข้อความ)
        out.append({
            "name": it.get("name") or parts[0],
            "detail": ", ".join(parts[1:]),
            "lat": float(it["lat"]), "lon": float(it["lon"]),
            "bbox": [float(bb[0]), float(bb[2]), float(bb[1]), float(bb[3])] if bb else None,
        })
    return out


@functools.lru_cache(maxsize=256)
def search(q: str, mode: str = "search", limit: int = 8) -> tuple[dict, ...]:
    q = q.strip()
    if len(q) < 2:
        return ()
    if mode == "suggest":
        return tuple(_photon(q, limit))
    res = []
    try:
        res = _nominatim(q, limit, True) or _nominatim(q, limit, False)
    except requests.RequestException:
        pass
    return tuple(res or _photon(q, limit))
