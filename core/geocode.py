"""ค้นหาชื่อสถานที่ → พิกัด (บริการฟรี ไม่ต้องมี API key)

แหล่งหลัก: Esri World Geocoder (มีวัด หมู่บ้าน ร้านค้า ในไทยครบกว่า OSM มาก) — ใช้ค้นอย่างเดียว ไม่เก็บผลถาวร
แหล่งเสริม: OpenStreetMap (Photon / Nominatim)
- suggest : Esri suggest (+ หาพิกัดของแต่ละรายการพร้อมกัน) + Photon ระหว่างพิมพ์
- search  : Esri + Nominatim (รอบบริเวณที่ดูอยู่ แล้วค่อยทั้งภูมิภาค) + Photon พร้อมกัน รวมผล ตัดซ้ำ

ผลใกล้ "จุดอ้างอิง" ขึ้นก่อน: ตำแหน่งกลางแผนที่ที่ผู้ใช้ดูอยู่ (ไม่ส่งมา = หนองคาย พื้นที่กองกำลังฯ)
รองรับอักษรย่อ รพ. ร.ร. สภ. อบต. อ. จ. ต. บ. และชื่อติดกันแบบ "ด่านหนองคาย" (ลองเว้นวรรคหลังคำนำหน้า)
ต้องใช้อินเทอร์เน็ต
"""
from __future__ import annotations

import functools
import math
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import requests

UA = {"User-Agent": "S.BorderWatch/2.0 (desktop GIS app)"}
TIMEOUT = 8
PHOTON = "https://photon.komoot.io/api/"
NOMINATIM = "https://nominatim.openstreetmap.org/search"
ESRI = "https://geocode.arcgis.com/arcgis/rest/services/World/GeocodeServer"
ESRI_COUNTRIES = "THA,LAO,MMR,KHM,MYS"
REGION = "th,la,mm,kh,my"
CENTER = (17.88, 102.74)  # ค่าเริ่มต้นของจุดอ้างอิง: หนองคาย (พื้นที่กองกำลังสุรศักดิ์มนตรี)
NEAR_KM = 150             # ผลในรัศมีนี้จากจุดอ้างอิงขึ้นก่อน
_TH = "฀-๿"
ABBR = [  # (รูปย่อ ที่ไม่ได้อยู่กลางคำไทย, คำเต็ม) — ยาวก่อนสั้น
    (r"รพ\.?\s*สต\.", "โรงพยาบาลส่งเสริมสุขภาพตำบล"), (r"รพ\.", "โรงพยาบาล"), (r"ร\.\s*ร\.|รร\.", "โรงเรียน"),
    (r"สภ\.", "สถานีตำรวจภูธร"), (r"อบต\.", "องค์การบริหารส่วนตำบล"), (r"ทต\.", "เทศบาลตำบล"),
    (r"อ\.", "อำเภอ"), (r"จ\.", "จังหวัด"), (r"ต\.", "ตำบล"), (r"บ\.", "บ้าน"),
]
PREFIX = r"^(ด่านพรมแดน|ด่านศุลกากร|ด่าน|บ้าน|วัด|โรงเรียน|โรงพยาบาล|สะพาน|ท่าเรือ|ตลาด|อำเภอ|ตำบล|จังหวัด)(?=[ก-๙])"

_nomi_lock = threading.Lock()
_nomi_last = [0.0]


def expand(q: str) -> str:
    """อักษรย่อ → คำเต็ม เช่น "รพ.หนองคาย" → "โรงพยาบาลหนองคาย" """
    for pat, full in ABBR:
        q = re.sub(rf"(?<![{_TH}]){pat}\s*", full, q)
    return q.strip()


def _km(a, b) -> float:
    dy = (a[0] - b[0]) * 111.0
    dx = (a[1] - b[1]) * 111.0 * math.cos(math.radians((a[0] + b[0]) / 2))
    return math.hypot(dx, dy)


def _photon(q: str, limit: int, center) -> list[dict]:
    r = requests.get(PHOTON, params={"q": q, "limit": limit, "lat": center[0], "lon": center[1],
                                     "location_bias_scale": 0.1, "zoom": 10},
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


def _esri_item(c: dict) -> dict:
    a, loc, ext = c.get("attributes", {}), c["location"], c.get("extent")
    return {
        "name": a.get("PlaceName") or c.get("address", ""),
        "detail": a.get("Place_addr") or c.get("address", ""),
        "lat": loc["y"], "lon": loc["x"],
        "bbox": [ext["ymin"], ext["xmin"], ext["ymax"], ext["xmax"]] if ext else None,  # [s, w, n, e]
    }


def _esri_find(q: str, limit: int, center, magic: str | None = None) -> list[dict]:
    params = {"SingleLine": q, "f": "json", "maxLocations": limit, "location": f"{center[1]},{center[0]}",
              "countryCode": ESRI_COUNTRIES, "langCode": "TH", "outFields": "PlaceName,Place_addr"}
    if magic:
        params["magicKey"] = magic
    r = requests.get(f"{ESRI}/findAddressCandidates", params=params, headers=UA, timeout=TIMEOUT)
    r.raise_for_status()
    return [_esri_item(c) for c in r.json().get("candidates", []) if c.get("score", 0) >= 80]


def _esri_suggest(q: str, limit: int, center) -> list[dict]:
    """รายการแนะนำระหว่างพิมพ์ แล้วหาพิกัดของแต่ละรายการพร้อมกัน"""
    r = requests.get(f"{ESRI}/suggest", params={"text": q, "f": "json", "maxSuggestions": limit,
                                                "location": f"{center[1]},{center[0]}",
                                                "countryCode": ESRI_COUNTRIES}, headers=UA, timeout=TIMEOUT)
    r.raise_for_status()
    sugg = [x for x in r.json().get("suggestions", []) if not x.get("isCollection")]
    if not sugg:
        return []
    with ThreadPoolExecutor(min(6, len(sugg))) as ex:
        found = list(ex.map(lambda x: _safe(_esri_find, x["text"], 1, center, x["magicKey"]), sugg))
    return [f[0] for f in found if f]


def _nominatim(q: str, limit: int, center=None, span: float = 1.5) -> list[dict]:
    """center = ค้นเฉพาะในกรอบ ±span องศารอบจุดนั้น · None = ทั้งภูมิภาค
    เว้นอย่างน้อย 1 วินาทีระหว่างคำขอ (เงื่อนไขการใช้ Nominatim)"""
    params = {"q": q, "format": "jsonv2", "limit": limit, "accept-language": "th,en", "countrycodes": REGION}
    if center:
        la, lo = center
        params.update(viewbox=f"{lo - span},{la + span},{lo + span},{la - span}", bounded=1)
    with _nomi_lock:
        wait = 1.05 - (time.monotonic() - _nomi_last[0])
        if wait > 0:
            time.sleep(wait)
        try:
            r = requests.get(NOMINATIM, params=params, headers=UA, timeout=TIMEOUT)
        finally:
            _nomi_last[0] = time.monotonic()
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


def _merge(lists, center, limit) -> list[dict]:
    """รวมผลหลายแหล่ง ตัดซ้ำ (ห่างกันไม่เกิน 300 ม.) เรียงผลใกล้จุดอ้างอิงขึ้นก่อน (ลำดับเดิมในแต่ละกลุ่ม)"""
    out = []
    for lst in lists:
        for it in lst:
            if not any(_km((it["lat"], it["lon"]), (o["lat"], o["lon"])) < 0.3 for o in out):
                out.append(it)
    near = [it for it in out if _km((it["lat"], it["lon"]), center) <= NEAR_KM]
    far = [it for it in out if it not in near]
    return (near + far)[:limit]


def _safe(fn, *a):
    try:
        return fn(*a)
    except requests.RequestException:
        return None


@functools.lru_cache(maxsize=256)
def _search(q: str, mode: str, center: tuple[float, float], limit: int) -> tuple[dict, ...]:
    q2 = expand(q)
    spaced = re.sub(PREFIX, r"\1 ", q2)  # "ด่านหนองคาย" → "ด่าน หนองคาย"
    if mode == "suggest":
        with ThreadPoolExecutor(2) as ex:
            f_es = ex.submit(_safe, _esri_suggest, q2, 6, center)
            ph = _safe(_photon, q2, limit, center)
            es = f_es.result()
        if es is None and ph is None:
            raise requests.ConnectionError("ติดต่อบริการค้นหาสถานที่ไม่ได้")
        lists = [es or [], ph or []]
        if sum(len(x) for x in lists) < 3 and spaced != q2:
            lists.append(_safe(_photon, spaced, limit, center) or [])
        return tuple(_merge(lists, center, limit))
    with ThreadPoolExecutor(4) as ex:
        f_sg = ex.submit(_safe, _esri_suggest, q2, 5, center)   # คำค้นไม่ครบ/ชื่อติดกัน รายการแนะนำเจอได้ดีกว่า
        f_es = ex.submit(_safe, _esri_find, q2, limit, center)
        f_ph = ex.submit(_safe, _photon, q2, limit, center)
        local = _safe(_nominatim, q2, limit, center)          # รอบบริเวณที่ดูอยู่ก่อน
        wide = _safe(_nominatim, q2, limit) if not local or len(local) < 3 else []
        ph, es, sg = f_ph.result(), f_es.result(), f_sg.result()
    if sg is None and es is None and local is None and wide is None and ph is None:
        raise requests.ConnectionError("ติดต่อบริการค้นหาสถานที่ไม่ได้")
    lists = [es or [], sg or [], local or [], ph or [], wide or []]
    if sum(len(x) for x in lists) < 3 and spaced != q2:
        lists.append(_safe(_photon, spaced, limit, center) or [])
    return tuple(_merge(lists, center, limit))


def search(q: str, mode: str = "search", lat: float | None = None, lon: float | None = None,
           limit: int = 8) -> tuple[dict, ...]:
    """lat/lon = จุดอ้างอิง (กลางแผนที่ที่ดูอยู่) · ปัดเป็น 0.25° ให้ใช้ cache ร่วมกันได้"""
    q = q.strip()
    if len(q) < 2:
        return ()
    center = (round(lat * 4) / 4, round(lon * 4) / 4) if lat is not None and lon is not None else CENTER
    return _search(q, mode, center, limit)


def _th_admin(a: dict) -> list[str]:
    """ที่อยู่ในไทย → ["ต.ท่าสายลวด", "อ.แม่สอด", "จ.ตาก"] (กรุงเทพฯ: แขวง/เขต)"""
    out = []
    tambon = a.get("subdistrict") or a.get("town") or a.get("village") or a.get("municipality")
    amphoe = a.get("county") or a.get("district")
    if tambon and tambon.startswith("อำเภอ"):
        tambon, amphoe = None, amphoe or tambon
    if a.get("suburb", "").startswith("เขต"):
        tambon, amphoe = a.get("quarter") or tambon, a["suburb"]
    if tambon and not tambon.startswith(("แขวง", "เทศบาล")):
        out.append(tambon if tambon.startswith("ต.") else "ต." + tambon.removeprefix("ตำบล"))
    elif tambon and tambon.startswith("แขวง"):
        out.append(tambon)
    if amphoe:
        out.append("อ." + amphoe.removeprefix("อำเภอ") if amphoe.startswith("อำเภอ") else amphoe)
    prov = a.get("province") or a.get("state")
    if prov:
        out.append("จ." + prov.removeprefix("จังหวัด") if prov.startswith("จังหวัด") else prov)
    elif a.get("city"):
        out.append(a["city"])
    return out


@functools.lru_cache(maxsize=128)
def area_name(lat: float, lon: float) -> str:
    """ชื่อบริเวณจากพิกัด (สำหรับหัวแผนที่) เช่น "ต.ท่าสายลวด อ.แม่สอด จ.ตาก"
    นอกประเทศไทยต่อท้ายชื่อประเทศ เช่น "เมียวดี จังหวัดเมียวดี รัฐกะเหรี่ยง (ประเทศเมียนมา)"
    """
    r = requests.get("https://nominatim.openstreetmap.org/reverse",
                     params={"lat": round(lat, 5), "lon": round(lon, 5), "format": "jsonv2", "zoom": 14,
                             "accept-language": "th,en"}, headers=UA, timeout=TIMEOUT)
    r.raise_for_status()
    a = r.json().get("address") or {}
    if a.get("country_code") == "th":
        parts = _th_admin(a)
    else:
        parts = [a.get(k) for k in ("town", "city", "village", "county", "state")]
        parts = [p for p in parts if p and not any("က" <= ch <= "႟" for ch in p)]  # ตัดอักษรพม่า
        if a.get("country"):
            parts.append(f"({a['country']})")
    return " ".join(dict.fromkeys(p for p in parts if p))
