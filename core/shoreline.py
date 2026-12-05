"""วิเคราะห์เกาะ/ดอน และตลิ่ง จากแผนที่น้ำ 2 ห้วงเวลา (ดาวเทียมหรือโดรน)

ผลลัพธ์: พื้นที่เกาะแต่ละเกาะ (ไร่) ก่อน/หลัง, พื้นที่ถูกกัดเซาะ/ดินงอก, ระยะตลิ่งขยับ (ม.)
"""
from __future__ import annotations

import numpy as np
import shapely
from rasterio.features import shapes
from scipy import ndimage
from shapely.geometry import shape

from .coords import describe, transformer

RAI_M2 = 1600.0


def water_mndwi(bands: dict, valid: np.ndarray) -> np.ndarray:
    """แผนที่น้ำจากดาวเทียม: MNDWI (เขียว, SWIR) เกณฑ์ปรับอัตโนมัติ (Otsu) ภายใน 0–0.3"""
    g, s = bands["G"], bands["S1"]
    with np.errstate(divide="ignore", invalid="ignore"):
        m = (g - s) / (g + s)
    v = m[valid & np.isfinite(m)]
    th = 0.0
    if v.size > 500:
        th = float(np.clip(otsu(v), -0.05, 0.3))
    w = (np.nan_to_num(m, nan=-1) > th) & valid
    w = ndimage.binary_opening(w)
    return ndimage.binary_closing(w)


def otsu(v: np.ndarray, bins: int = 256) -> float:
    h, e = np.histogram(v, bins=bins)
    c = (e[:-1] + e[1:]) / 2
    w0 = np.cumsum(h)
    w1 = w0[-1] - w0
    m0 = np.cumsum(h * c) / np.maximum(w0, 1)
    m1 = (np.sum(h * c) - np.cumsum(h * c)) / np.maximum(w1, 1)
    return float(c[np.argmax(w0 * w1 * (m0 - m1) ** 2)])


def islands(water: np.ndarray, valid: np.ndarray, min_px: int = 20) -> np.ndarray:
    """เกาะ = ผืนดินที่ล้อมรอบด้วยน้ำ (ไม่แตะขอบพื้นที่วิเคราะห์ / ไม่ติดฝั่ง)"""
    land = valid & ~water
    lab, n = ndimage.label(land)
    if n == 0:
        return lab
    border = np.zeros_like(land)
    border[0, :] = border[-1, :] = border[:, 0] = border[:, -1] = True
    border |= ndimage.binary_dilation(~valid, iterations=2)  # ติดขอบข้อมูล = ไม่แน่ใจว่าเป็นเกาะ
    touch = np.unique(lab[border & land])
    sizes = ndimage.sum(land, lab, np.arange(n + 1))
    keep = np.ones(n + 1, bool)
    keep[0] = False
    keep[touch] = False
    keep &= sizes >= min_px
    out = np.where(keep[lab], lab, 0)
    # เรียงเลขใหม่
    u = np.unique(out[out > 0])
    remap = np.zeros(out.max() + 1, int)
    remap[u] = np.arange(1, len(u) + 1)
    return remap[out]


def main_water(w: np.ndarray, gsd: float) -> np.ndarray:
    """ลำน้ำหลัก = ผืนน้ำขนาดใหญ่ (≥ 20% ของผืนที่ใหญ่สุด และ ≥ 2 เฮกตาร์)"""
    lab, n = ndimage.label(w)
    if n == 0:
        return w
    sizes = ndimage.sum(w, lab, np.arange(n + 1))
    keep = (sizes >= 0.2 * sizes.max()) & (sizes * gsd * gsd >= 20000)
    keep[0] = False
    return keep[lab]


def _polys(mask: np.ndarray, transform, simplify: float):
    out = []
    for g, _ in shapes(mask.astype(np.uint8), mask=mask, transform=transform, connectivity=8):
        p = shape(g).simplify(simplify, preserve_topology=True)
        if not p.is_empty:
            out.append(p)
    return out


def analyze(water_old: np.ndarray, water_new: np.ndarray, valid: np.ndarray, transform, crs: str) -> dict:
    """เปรียบเทียบแผนที่น้ำ 2 ห้วง → เกาะ, กัดเซาะ, ดินงอก, ระยะตลิ่งขยับ"""
    gsd = abs(transform.a)
    px_rai = gsd * gsd / RAI_M2
    tr4326 = transformer(crs, 4326)

    def to4326(g):
        return shapely.transform(g, lambda xy: np.column_stack(tr4326.transform(xy[:, 0], xy[:, 1])))

    min_px = max(4, int(400 / (gsd * gsd)))  # เกาะเล็กสุด ~ 400 ตร.ม.
    io = islands(water_old, valid, min_px)
    inew = islands(water_new, valid, min_px)

    isl = []
    # จับคู่เกาะเก่า ↔ ใหม่ จากพื้นที่ซ้อนทับ
    used_new = set()
    for k in range(1, io.max() + 1):
        mo = io == k
        ov = inew[mo]
        ov = ov[ov > 0]
        j = int(np.bincount(ov).argmax()) if ov.size else 0
        mn = (inew == j) if j else np.zeros_like(mo)
        if j:
            used_new.add(j)
        a_o, a_n = mo.sum() * px_rai, mn.sum() * px_rai
        geom = shapely.union_all(_polys(mn if j else mo, transform, gsd))
        c = to4326(geom).representative_point()
        isl.append({"area_old_rai": round(a_o, 1), "area_new_rai": round(a_n, 1),
                    "change_rai": round(a_n - a_o, 1),
                    "change_pct": round((a_n - a_o) / a_o * 100, 1) if a_o else None,
                    "status": "หายไป" if not j else ("ขยาย" if a_n > a_o * 1.02 else ("หดลง" if a_n < a_o * 0.98 else "คงที่")),
                    "geom_old": to4326(shapely.union_all(_polys(mo, transform, gsd))),
                    "geom_new": to4326(geom) if j else None, "center": describe(c.x, c.y)})
    for j in range(1, inew.max() + 1):
        if j in used_new:
            continue
        mn = inew == j
        geom = to4326(shapely.union_all(_polys(mn, transform, gsd)))
        c = geom.representative_point()
        isl.append({"area_old_rai": 0.0, "area_new_rai": round(mn.sum() * px_rai, 1), "change_rai": round(mn.sum() * px_rai, 1),
                    "change_pct": None, "status": "เกาะเกิดใหม่", "geom_old": None, "geom_new": geom, "center": describe(c.x, c.y)})
    isl.sort(key=lambda r: -max(r["area_old_rai"], r["area_new_rai"]))
    for i, r in enumerate(isl, 1):
        r["id"] = i
        r["name"] = f"ดอน/เกาะ {i}"

    # วิเคราะห์ตลิ่งเฉพาะ "ลำน้ำหลัก" (ตัดบ่อ/สระ/บ่อเลี้ยงปลาที่เปลี่ยนบ่อยออก)
    zone = ndimage.binary_dilation(main_water(water_old, gsd) | main_water(water_new, gsd),
                                   iterations=max(2, int(30 / gsd))) & valid
    erosion = zone & ~water_old & water_new      # ดิน → น้ำ
    accretion = zone & water_old & ~water_new    # น้ำ → ดิน
    erosion = ndimage.binary_opening(erosion)
    accretion = ndimage.binary_opening(accretion)

    # ระยะตลิ่งขยับ: จากแนวตลิ่งเก่าไปยังแนวตลิ่งใหม่ที่ใกล้ที่สุด
    def shoreline(w):
        return w & ndimage.binary_dilation(~w & valid) & zone

    so, sn = shoreline(water_old), shoreline(water_new)
    shift = {}
    if so.any() and sn.any():
        dist = ndimage.distance_transform_edt(~sn) * gsd
        d = dist[so]
        moved = d[d > gsd * 1.5]
        if moved.size:
            iy, ix = np.nonzero(so)
            k = int(np.argmax(d))
            x, y = transform * (ix[k] + 0.5, iy[k] + 0.5)
            lon, lat = tr4326.transform(x, y)
            shift = {"mean_m": round(float(moved.mean()), 1), "max_m": round(float(d.max()), 1),
                     "p90_m": round(float(np.percentile(moved, 90)), 1), "max_at": describe(lon, lat),
                     "moved_pct": round(moved.size / d.size * 100, 1)}

    def sl_geojson(w):
        lines = []
        for p in _polys(w, transform, gsd):
            lines.append(to4326(p.boundary))
        return shapely.geometry.mapping(shapely.union_all(lines)) if lines else None

    return {
        "islands": isl,
        "erosion_rai": round(erosion.sum() * px_rai, 2),
        "accretion_rai": round(accretion.sum() * px_rai, 2),
        "water_old_rai": round(water_old[valid].sum() * px_rai, 1),
        "water_new_rai": round(water_new[valid].sum() * px_rai, 1),
        "shift": shift,
        "shore_old": sl_geojson(water_old),
        "shore_new": sl_geojson(water_new),
    }


def to_json(res: dict) -> dict:
    """แปลง geometry เป็น GeoJSON เพื่อส่งให้หน้าจอ"""
    from shapely.geometry import mapping

    out = dict(res)
    out["islands"] = [
        {k: (mapping(v) if k.startswith("geom") and v is not None else v) for k, v in r.items()} for r in res["islands"]
    ]
    return out
