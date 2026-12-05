"""เส้นกริด MGRS (WGS84) สำหรับแสดงบนแผนที่และใส่ใน KMZ

ระยะกริดปรับตามการซูม: 100 กม. / 10 กม. / 1 กม. / 100 ม.
ป้ายชื่อแบบแผนที่ทหาร: ตัวเลข 2 หลักของกิโลเมตร (เช่น 51) และรหัสจัตุรัส 100 กม. (เช่น 47Q MU)
"""
from __future__ import annotations

import math

import numpy as np
from pyproj import Transformer
from shapely.geometry import LineString, box, mapping

from .coords import _MGRS


def spacing_for_zoom(z: float) -> int:
    if z < 8:
        return 100_000
    if z < 11:
        return 10_000
    if z < 15:
        return 1_000
    return 100


def _zones(w: float, e: float):
    z1 = int(math.floor((w + 180) / 6)) + 1
    z2 = int(math.floor((e + 180) / 6)) + 1
    return range(max(1, z1), min(60, z2) + 1)


def grid(w: float, s: float, e: float, n: float, zoom: float | None = None, step: int | None = None,
         max_lines: int = 400) -> dict:
    """คืน GeoJSON FeatureCollection: เส้นกริด (LineString) + ป้าย (Point)"""
    step = step or spacing_for_zoom(zoom or 12)
    feats = []
    hemi_north = (s + n) / 2 >= 0
    for zone in _zones(w, e):
        zw, ze = -180 + (zone - 1) * 6, -180 + zone * 6
        cw, ce = max(w, zw), min(e, ze)
        if cw >= ce:
            continue
        epsg = (32600 if hemi_north else 32700) + zone
        fwd = Transformer.from_crs(4326, epsg, always_xy=True)
        inv = Transformer.from_crs(epsg, 4326, always_xy=True)
        xs, ys = fwd.transform([cw, ce, cw, ce, (cw + ce) / 2, (cw + ce) / 2], [s, s, n, n, s, n])
        minx, maxx, miny, maxy = min(xs), max(xs), min(ys), max(ys)
        clip = box(cw, s, ce, n)
        e0, e1 = math.floor(minx / step) * step, math.ceil(maxx / step) * step
        n0, n1 = math.floor(miny / step) * step, math.ceil(maxy / step) * step
        if (e1 - e0) / step + (n1 - n0) / step > max_lines:
            continue
        ny = np.linspace(miny, maxy, 24)
        nx = np.linspace(minx, maxx, 24)
        for x in np.arange(e0, e1 + 1, step):
            lon, lat = inv.transform(np.full_like(ny, x), ny)
            ln = LineString(list(zip(lon, lat))).intersection(clip)
            if not ln.is_empty:
                feats.append({"type": "Feature", "geometry": mapping(ln),
                              "properties": {"kind": "E", "v": int(x), "label": _lab(x, step)}})
                # ป้ายที่ขอบล่าง
                p = ln.interpolate(0.03, normalized=True) if ln.geom_type == "LineString" else None
                if p is not None:
                    feats.append({"type": "Feature", "geometry": mapping(p),
                                  "properties": {"kind": "labelE", "label": _lab(x, step)}})
        for y in np.arange(n0, n1 + 1, step):
            lon, lat = inv.transform(nx, np.full_like(nx, y))
            ln = LineString(list(zip(lon, lat))).intersection(clip)
            if not ln.is_empty:
                feats.append({"type": "Feature", "geometry": mapping(ln),
                              "properties": {"kind": "N", "v": int(y), "label": _lab(y, step)}})
                p = ln.interpolate(0.03, normalized=True) if ln.geom_type == "LineString" else None
                if p is not None:
                    feats.append({"type": "Feature", "geometry": mapping(p),
                                  "properties": {"kind": "labelN", "label": _lab(y, step)}})
        # รหัสจัตุรัส 100 กม. ที่กึ่งกลางแต่ละช่อง
        sq = 100_000
        for x in np.arange(math.floor(minx / sq) * sq, maxx, sq):
            for y in np.arange(math.floor(miny / sq) * sq, maxy, sq):
                cx, cy = min(max(x + sq / 2, minx), maxx), min(max(y + sq / 2, miny), maxy)
                lon, lat = inv.transform(cx, cy)
                if not (cw <= lon <= ce and s <= lat <= n):
                    continue
                try:
                    code = _MGRS.toMGRS(lat, lon, MGRSPrecision=0)
                except Exception:  # noqa: BLE001
                    continue
                feats.append({"type": "Feature", "geometry": {"type": "Point", "coordinates": [lon, lat]},
                              "properties": {"kind": "square", "label": f"{code[:3]} {code[3:5]}"}})
    return {"type": "FeatureCollection", "features": feats, "step": step}


def _lab(v: float, step: int) -> str:
    """ป้ายเลขกริด: 1 กม./10 กม. → 2 หลักของกิโลเมตรภายในจัตุรัส 100 กม., 100 ม. → 3 หลัก"""
    v = int(round(v)) % 100_000
    if step >= 1000:
        return f"{v // 1000:02d}"
    return f"{v // 100:03d}"
