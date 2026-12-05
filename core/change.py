"""ตรวจหาการเปลี่ยนแปลงจากข้อมูลจริง 10 ม. (ไม่ใช้ภาพ AI เพื่อไม่ให้รายละเอียดที่ AI เติมขึ้นมาหลอกผล)

ประเภท (ใช้ร่วมกันทั้งดาวเทียมและโดรน):
  1 ถางป่า / เปิดพื้นที่        2 สิ่งปลูกสร้างใหม่ / ลานดิน
  3 น้ำรุก / ตลิ่งกัดเซาะ        4 พื้นที่เกษตร / พืชขึ้นใหม่
  5 ทางเดิน / ทางดิน / ถนนใหม่   6 ความผิดปกติอื่น (ควรตรวจสอบ)
  7 ดินงอก / เกาะขยาย / น้ำลด
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from scipy import ndimage

CLASSES = {
    1: {"name": "ถางป่า / เปิดพื้นที่", "color": "#ff2d2d"},
    2: {"name": "สิ่งปลูกสร้างใหม่ / ลานดิน", "color": "#ff9f1c"},
    3: {"name": "น้ำรุก / ตลิ่งกัดเซาะ", "color": "#2ec4ff"},
    4: {"name": "พื้นที่เกษตร / พืชขึ้นใหม่", "color": "#c6ff3d"},
    5: {"name": "ทางเดิน / ทางดิน / ถนนใหม่", "color": "#ff66c4"},
    6: {"name": "ความผิดปกติอื่น (ควรตรวจสอบ)", "color": "#e0aaff"},
    7: {"name": "ดินงอก / เกาะขยาย / น้ำลด", "color": "#c49a6c"},
    8: {"name": "รื้อถอน / สิ่งปลูกสร้างหายไป", "color": "#00f5d4"},
}
THIN = (2, 5)  # ประเภทที่เป็นเส้นแคบ ห้ามลบด้วย opening
RAI_M2 = 1600.0


@dataclass
class Params:
    min_area_rai: float = 0.5
    sensitivity: float = 1.0  # >1 = ไวขึ้น (เกณฑ์ต่ำลง), <1 = เข้มขึ้น
    agri_min_rai: float = 2.0  # เกษตรเปลี่ยนบ่อยตามฤดู → กรองขนาดเล็กออกมากกว่า

    def min_rai(self, c: int) -> float:
        if c == 4:
            return max(self.min_area_rai, self.agri_min_rai)
        if c == 6:
            return max(self.min_area_rai, 1.0)
        return self.min_area_rai


def normalize(old: dict, new: dict, valid: np.ndarray) -> dict:
    """ปรับความสว่างภาพใหม่ให้เทียบเท่าภาพเก่า (ชดเชยหมอกควัน/มุมแสงต่างกัน)

    จับคู่เปอร์เซ็นไทล์ที่ 10 และ 90 ของแต่ละแบนด์ (gain + offset) — หมอกควันเพิ่มค่าคงที่และลดความคมชัด
    พื้นที่ส่วนใหญ่ไม่เปลี่ยน จึงใช้การกระจายของทั้งภาพเป็นค่าอ้างอิงได้
    """
    out = {}
    for k, v in new.items():
        a, b = old[k][valid], v[valid]
        ok = np.isfinite(a) & np.isfinite(b)
        if ok.sum() < 100:
            out[k] = v
            continue
        a10, a90 = np.percentile(a[ok], [10, 90])
        b10, b90 = np.percentile(b[ok], [10, 90])
        if (a90 - a10) < 0.01 or (b90 - b10) < 0.01:  # ภาพแทบไม่มีความแปรปรวน → ไม่ปรับ
            out[k] = v
            continue
        gain = float(np.clip((a90 - a10) / max(b90 - b10, 1e-4), 0.5, 2.0))
        off = float(a10 - gain * b10)
        out[k] = (v * gain + off).astype(np.float32)
    return out


def _nd(a, b):
    with np.errstate(divide="ignore", invalid="ignore"):
        r = (a - b) / (a + b)
    return np.where(np.isfinite(r), r, np.nan).astype(np.float32)


def indices(bands: dict) -> dict:
    B, G, R, N, S1 = (bands[k] for k in ("B", "G", "R", "N", "S1"))
    return {
        "ndvi": _nd(N, R),
        "mndwi": _nd(G, S1),
        "ndbi": _nd(S1, N),
        "bsi": _nd(S1 + R, N + B),
        "bright": ((R + G + B) / 3).astype(np.float32),
    }


def classify(old: dict, new: dict, valid: np.ndarray, p: Params | None = None) -> np.ndarray:
    """old/new = dict แบนด์ (B,G,R,N,S1) → raster ประเภท (uint8, 0 = ไม่เปลี่ยน)"""
    p = p or Params()
    s = 1.0 / max(p.sensitivity, 0.1)
    new = normalize(old, new, valid)
    o, n = indices(old), indices(new)
    d_ndvi = n["ndvi"] - o["ndvi"]
    d_bright = n["bright"] - o["bright"]
    with np.errstate(invalid="ignore"):
        water_o = o["mndwi"] > 0.05
        water_n = n["mndwi"] > 0.05
        big = np.abs(n["mndwi"] - o["mndwi"]) > 0.2 * s
        water_gain = water_n & ~water_o & big   # ดิน → น้ำ
        water_loss = water_o & ~water_n & big   # น้ำ → ดิน

        # สิ่งปลูกสร้าง/ถนน: พื้นใหม่สว่าง ไม่มีพืช (พื้นเดิมไม่ใช่ป่าทึบ — ป่า → โล่ง นับเป็น 'ถางป่า')
        # กรณี: พืช → อาคาร (NDBI ขึ้น + NDVI ลง) หรือ ไร่โล่ง → ถนน/ลานดินอัด (สว่างขึ้นชัดเจน)
        built = (
            (o["ndvi"] <= 0.6)
            & (n["ndvi"] < 0.25)
            & (n["mndwi"] < 0)
            & (n["bright"] > 0.10)
            & (d_bright > 0.03 * s)
            & (
                (((n["ndbi"] - o["ndbi"]) > 0.08 * s) & (d_ndvi < -0.15 * s))
                | ((d_bright > 0.08 * s) & (n["bright"] > o["bright"] * (1 + 0.45 * s)))
            )
        )

        # ถนน/ทางใหม่บนพื้นดินเดิม: สเปกตรัมคล้ายดินไถ จึงดู "รูปร่าง" ประกอบ (ยาวและแคบ)
        road_cand = (
            (n["ndvi"] < 0.3)
            & (n["mndwi"] < 0)
            & (d_bright > 0.035 * s)
            & (n["bright"] > o["bright"] * (1 + 0.25 * s))
        )
        trail = elongated(road_cand) & ~built

        forest_loss = (o["ndvi"] > 0.6) & (n["ndvi"] < 0.45) & (d_ndvi < -0.25 * s) & ~water_n

        agri = (
            ((o["ndvi"] >= 0.25) & (o["ndvi"] <= 0.6) & (d_ndvi < -0.2 * s))
            | ((o["ndvi"] < 0.3) & (n["ndvi"] > 0.5) & (d_ndvi > 0.25 * s))
        ) & ~water_o & ~water_n

        anomaly = change_zscore(old, new, valid) > 4.5 / max(p.sensitivity, 0.1)

    cls = np.zeros(valid.shape, np.uint8)
    # ลำดับความสำคัญ (ตัวหลังทับตัวหน้า): ผิดปกติ < เกษตร < ถางป่า < ทาง < สิ่งปลูกสร้าง < น้ำ
    cls[anomaly] = 6
    cls[agri] = 4
    cls[forest_loss] = 1
    cls[trail] = 5
    cls[built] = 2
    cls[water_gain] = 3
    cls[water_loss] = 7
    cls[~valid] = 0
    return clean(cls, p)


def change_zscore(old: dict, new: dict, valid: np.ndarray) -> np.ndarray:
    """ขนาดการเปลี่ยนแปลงรวมทุกแบนด์ (หน่วย = ส่วนเบี่ยงเบนมาตรฐานแบบทนทาน) ใช้หาจุดผิดปกติ"""
    z = np.zeros(valid.shape, np.float32)
    for k in old:
        d = (new[k] - old[k]).astype(np.float32)
        v = d[valid & np.isfinite(d)]
        if v.size < 100:
            continue
        med = np.median(v)
        mad = np.median(np.abs(v - med)) * 1.4826 + 1e-6
        z += ((np.nan_to_num(d) - med) / mad) ** 2
    z = np.sqrt(z / max(len(old), 1))
    z = ndimage.uniform_filter(z, 3)
    z[~valid] = 0
    return z


def elongated(mask: np.ndarray, min_len_px: float = 20, min_ratio: float = 4.0, max_width_px: float = 3.5) -> np.ndarray:
    """เก็บเฉพาะกลุ่มพิกเซลที่ยาวและแคบ (ลักษณะถนน/ทาง) โดยดูแกนหลักของการกระจายตัว

    max_width_px: ความกว้างเฉลี่ยสูงสุด (พื้นที่ ÷ ความยาว) — แปลงเกษตรยาวๆ กว้าง 60 ม. ไม่ใช่ถนน
    (ค่าเริ่มต้น 3.5 พิกเซล = 35 ม. ที่ดาวเทียม 10 ม.)"""
    lab, nlab = ndimage.label(mask, structure=np.ones((3, 3)))
    if nlab == 0:
        return np.zeros_like(mask)
    keep = np.zeros(nlab + 1, bool)
    for i, sl in enumerate(ndimage.find_objects(lab), 1):
        if sl is None:
            continue
        ys, xs = np.nonzero(lab[sl] == i)
        if ys.size < 12:
            continue
        cov = np.cov(np.vstack([xs, ys]).astype(np.float64))
        ev = np.sort(np.linalg.eigvalsh(cov))[::-1]
        length = 4 * np.sqrt(max(ev[0], 0))
        width = 4 * np.sqrt(max(ev[1], 0)) + 1
        keep[i] = length >= min_len_px and length / width >= min_ratio and ys.size / length <= max_width_px
    return keep[lab]


def clean(cls: np.ndarray, p: Params, res: float = 10.0) -> np.ndarray:
    """ลบจุดเล็กๆ (สัญญาณรบกวน) และอุดรู"""
    out = np.zeros_like(cls)
    st = ndimage.generate_binary_structure(2, 1)
    eight = np.ones((3, 3))
    masks = {}
    for c in CLASSES:
        m = cls == c
        if not m.any():
            continue
        if c not in THIN:  # ถนน/ทางเป็นเส้นแคบ 1–2 พิกเซล อย่าลบด้วย opening
            m = ndimage.binary_opening(m, structure=st)
        masks[c] = ndimage.binary_closing(m, structure=st)
    if not masks:
        return out
    # ขนาดของ "กลุ่มการเปลี่ยนแปลง" ที่ติดกัน (ต่างประเภทได้ เช่น รื้ออาคาร + ตัดต้นไม้รอบๆ)
    union = np.zeros(cls.shape, bool)
    for c, m in masks.items():
        if c not in (4, 6):  # เกษตร/ความผิดปกติ มีเกณฑ์ขนาดเฉพาะ ไม่รวมกลุ่ม
            union |= m
    ulab, un = ndimage.label(union, structure=eight)
    usize = np.zeros(un + 1)
    if un:
        usize[1:] = ndimage.sum(union, ulab, index=np.arange(1, un + 1))
    for c, m in masks.items():
        min_px = max(2, int(round(p.min_rai(c) * RAI_M2 / (res * res))))
        lab, nlab = ndimage.label(m, structure=eight)
        if nlab == 0:
            continue
        idx = np.arange(1, nlab + 1)
        sizes = ndimage.sum(m, lab, index=idx)
        keep = np.zeros(nlab + 1, bool)
        keep[1:] = sizes >= min_px
        if c not in (4, 6) and un:
            # ชิ้นเล็กของประเภทนี้ เก็บไว้ได้ถ้าอยู่ในกลุ่มใหญ่พอ (ชิ้นต้อง ≥ 10% ของขนาดขั้นต่ำ ไม่ใช่จุดรบกวน)
            grp = ndimage.maximum(usize[ulab], lab, index=idx)
            keep[1:] |= (np.asarray(grp) >= min_px) & (sizes >= max(2, min_px * 0.1))
        m = keep[lab]
        out[m & (out == 0)] = c
    return out


def polygonize(cls: np.ndarray, transform, crs: str, simplify_m: float = 5.0) -> list[dict]:
    """raster ประเภท → รายการ polygon พร้อมพื้นที่ (ไร่) และพิกัดจุดกึ่งกลาง"""
    from rasterio.features import shapes
    from shapely.geometry import shape
    import shapely

    from .coords import describe, transformer

    tr = transformer(crs, 4326)
    feats = []
    for geom, val in shapes(cls, mask=cls > 0, transform=transform, connectivity=8):
        c = int(val)
        g = shape(geom).simplify(simplify_m, preserve_topology=True)
        if g.is_empty:
            continue
        area_rai = g.area / RAI_M2
        g4326 = shapely.transform(g, lambda xy: np.column_stack(tr.transform(xy[:, 0], xy[:, 1])))
        pt = g4326.representative_point()
        feats.append(
            {
                "cls": c,
                "name": CLASSES[c]["name"],
                "color": CLASSES[c]["color"],
                "area_rai": round(area_rai, 2),
                "geom_utm": g,
                "geom": g4326,
                "center": describe(pt.x, pt.y),
            }
        )
    feats.sort(key=lambda f: -f["area_rai"])
    for i, f in enumerate(feats, 1):
        f["id"] = i
    return feats


def summary(feats: list[dict]) -> list[dict]:
    out = []
    for c, info in CLASSES.items():
        fs = [f for f in feats if f["cls"] == c]
        out.append(
            {
                "cls": c,
                "name": info["name"],
                "color": info["color"],
                "count": len(fs),
                "area_rai": round(sum(f["area_rai"] for f in fs), 1),
            }
        )
    return out
