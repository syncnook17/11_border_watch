"""GeoAI: ตรวจจับวัตถุจากภาพความละเอียดสูง (โดรน / ภาพถ่ายทางอากาศ ≤ 1 ม.)

- อาคาร/หลังคา/เพิง : UNet++ EfficientNet-B4 (WHU Building, 0.3 ม.)  Apache-2.0
- ยานพาหนะ/เรือ/ฯลฯ : YOLO11s-OBB (DOTA v1)                         AGPL-3.0 (Ultralytics)

ภาพดาวเทียม 10 ม. (และภาพ AI 2.5 ม.) ละเอียดไม่พอสำหรับวัตถุเหล่านี้
"""
from __future__ import annotations

import json
import threading

import numpy as np
import rasterio
from rasterio.enums import Resampling
from rasterio.transform import from_origin
from rasterio.vrt import WarpedVRT
from scipy import ndimage

from . import gpu
from .paths import MODEL_DIR

BLD_GSD = 0.3     # ความละเอียดที่โมเดลอาคารเทรนมา (ม./พิกเซล)
OBJ_GSD = 0.15    # ความละเอียดที่เหมาะกับรถ/เรือ (รถเก๋ง ~30 พิกเซล)
MAX_GSD = 1.0     # ภาพหยาบกว่านี้ไม่ตรวจวัตถุ

OBJ_TH = {
    "small vehicle": ("รถยนต์ / รถเล็ก", "#ffd60a"),
    "large vehicle": ("รถบรรทุก / รถใหญ่", "#ff7b00"),
    "ship": ("เรือ", "#00e5ff"),
    "helicopter": ("เฮลิคอปเตอร์", "#ff3df2"),
    "plane": ("อากาศยาน", "#ff3df2"),
    "harbor": ("ท่าเรือ", "#4dabf7"),
    "bridge": ("สะพาน", "#adb5bd"),
    "storage tank": ("ถังเก็บ", "#b197fc"),
}
BUILDING = ("อาคาร / หลังคา / เพิง", "#ff2d55")
# ความมั่นใจขั้นต่ำรายชนิด (ชนิดที่หายากในพื้นที่ชายแดนใช้เกณฑ์สูงกว่า กันทายผิด)
# คลาสที่พบน้อยในงานชายแดนและผิดง่าย ต้องมั่นใจสูงกว่า (ทดสอบภาพโดรน: หลังคาแดง → "เรือ" 0.47, ขอบบ่อ → "สะพาน" 0.47)
CONF_MIN = {"plane": 0.6, "helicopter": 0.6, "storage tank": 0.5, "harbor": 0.55, "bridge": 0.6, "ship": 0.55}
# วัตถุที่ไม่ควรอยู่บนหลังคาอาคาร: ถ้าซ้อนกับอาคารที่ตรวจพบ ≥ 50% ถือว่าเป็นอาคาร (ตัดทิ้ง)
NOT_ON_ROOF = ("ship", "harbor", "bridge", "storage tank")
# ความยาวด้านยาวที่สมเหตุสมผล (เมตร)
SIZE_M = {"small vehicle": (2.5, 7.5), "large vehicle": (5, 30), "ship": (2.5, 250), "plane": (8, 80),
          "helicopter": (8, 30), "storage tank": (2, 80), "harbor": (8, 1000), "bridge": (8, 2000)}

_lock = threading.Lock()
_sess: dict = {}


class Cancelled(Exception):
    pass


def _session(name: str):
    with _lock:
        if name in _sess:
            return _sess[name]
        import onnxruntime as ort

        p = MODEL_DIR / name
        if not p.exists():
            _sess[name] = None
            return None
        for prov in (gpu.providers(True), gpu.providers(False)):
            if prov[0] != "CPUExecutionProvider" and "DmlExecutionProvider" not in ort.get_available_providers():
                continue
            try:
                so = ort.SessionOptions()
                so.add_session_config_entry("session.intra_op.allow_spinning", "0")
                if prov[0] != "CPUExecutionProvider":
                    so.enable_mem_pattern = False
                    so.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
                s = ort.InferenceSession(str(p), so, providers=prov)
                shp = s.get_inputs()[0].shape
                x = np.zeros((1, 3, shp[2], shp[3]), np.float32)
                s.run(None, {s.get_inputs()[0].name: x})
                _sess[name] = s
                return s
            except Exception:  # noqa: BLE001
                continue
        _sess[name] = None
        return None


def device_name() -> str:
    s = _session("objects_yolo11s_obb_dota.onnx") or _session("buildings_whu_unetpp.onnx")
    if s is None:
        return "-"
    return f"GPU {gpu.gpu_name()}" if s.get_providers()[0] == "DmlExecutionProvider" else "CPU"


def models_available() -> dict:
    return {
        "buildings": (MODEL_DIR / "buildings_whu_unetpp.onnx").exists(),
        "objects": (MODEL_DIR / "objects_yolo11s_obb_dota.onnx").exists(),
    }


# ----------------------------------------------------------------------------
# อ่านภาพที่ความละเอียดที่ต้องการ (ในระบบ UTM ของภาพ)
# ----------------------------------------------------------------------------

def native_gsd(path: str) -> float:
    with rasterio.open(path) as s:
        if s.crs and s.crs.is_geographic:
            return abs(s.res[0]) * 111320.0
        return abs(s.res[0])


def read_rgb_at(path: str, gsd: float, bounds_utm=None, crs=None):
    """→ (rgb uint8 (3,H,W), valid (H,W), transform, crs)"""
    from .drone import open_best

    with open_best(path, gsd) as src:
        dst_crs = crs or src.crs
        if src.crs.is_geographic and crs is None:
            from .coords import utm_epsg

            lon = (src.bounds.left + src.bounds.right) / 2
            lat = (src.bounds.top + src.bounds.bottom) / 2
            dst_crs = f"EPSG:{utm_epsg(lon, lat)}"
        with WarpedVRT(src, crs=dst_crs, resampling=Resampling.average) as v0:
            b = bounds_utm or v0.bounds
        minx, miny, maxx, maxy = b
        w = max(1, int(round((maxx - minx) / gsd)))
        h = max(1, int(round((maxy - miny) / gsd)))
        tr = from_origin(minx, maxy, gsd, gsd)
        with WarpedVRT(src, crs=dst_crs, transform=tr, width=w, height=h, resampling=Resampling.average) as v:
            idx = [1, 2, 3] if src.count >= 3 else [1, 1, 1]
            rgb = v.read(idx)
            msk = v.dataset_mask() > 0
    rgb = rgb.astype(np.uint8) if rgb.dtype == np.uint8 else _to8(rgb)
    # พื้นหลังสีขาว/ดำล้วนรอบภาพโดรน = ไม่มีข้อมูล
    s = rgb.astype(np.int16).sum(0)
    msk &= ~((s >= 3 * 250) | (s <= 3 * 3))
    msk = ndimage.binary_opening(msk, iterations=2)
    return rgb, msk, tr, str(dst_crs)


def _to8(a):
    a = a.astype(np.float32)
    lo, hi = np.percentile(a[a > 0], [1, 99]) if (a > 0).any() else (0, 1)
    return np.clip((a - lo) / max(hi - lo, 1e-6) * 255, 0, 255).astype(np.uint8)


# ----------------------------------------------------------------------------
# อาคาร
# ----------------------------------------------------------------------------

def building_prob(rgb: np.ndarray, valid: np.ndarray, progress=None, cancel=None) -> np.ndarray:
    sess = _session("buildings_whu_unetpp.onnx")
    if sess is None:
        raise RuntimeError("ไม่พบโมเดลตรวจจับอาคาร (models/buildings_whu_unetpp.onnx)")
    T, OV = 512, 128
    step = T - OV
    _, H, W = rgb.shape
    acc = np.zeros((H, W), np.float32)
    wsum = np.zeros((H, W), np.float32)
    ramp = np.minimum(np.arange(T) + 1, np.arange(T)[::-1] + 1).astype(np.float32)
    wt = np.minimum.outer(ramp, ramp)
    wt = np.minimum(wt / OV, 1.0)
    ys = list(range(0, max(H - T, 0) + 1, step)) or [0]
    xs = list(range(0, max(W - T, 0) + 1, step)) or [0]
    if ys[-1] + T < H:
        ys.append(H - T)
    if xs[-1] + T < W:
        xs.append(W - T)
    coords = [(max(y, 0), max(x, 0)) for y in ys for x in xs]
    coords = [c for c in coords if valid[c[0]:c[0] + T, c[1]:c[1] + T].any()]
    B = 4
    for i in range(0, len(coords), B):
        if cancel and cancel():
            raise Cancelled()
        chunk = coords[i:i + B]
        batch = np.zeros((len(chunk), 3, T, T), np.float32)
        for k, (y, x) in enumerate(chunk):
            t = rgb[:, y:y + T, x:x + T]
            batch[k, :, :t.shape[1], :t.shape[2]] = t / 255.0
        p = sess.run(None, {"image": batch})[0][:, 0]
        for k, (y, x) in enumerate(chunk):
            hh, ww = min(T, H - y), min(T, W - x)
            acc[y:y + hh, x:x + ww] += p[k, :hh, :ww] * wt[:hh, :ww]
            wsum[y:y + hh, x:x + ww] += wt[:hh, :ww]
        if progress:
            progress(min(1.0, (i + B) / max(len(coords), 1)), f"AI ตรวจหาอาคาร {min(i + B, len(coords))}/{len(coords)}")
    prob = np.where(wsum > 0, acc / np.maximum(wsum, 1e-6), 0)
    prob[~valid] = 0
    return prob


def building_prob_tta(rgb: np.ndarray, valid: np.ndarray, progress=None, cancel=None) -> np.ndarray:
    """เฉลี่ยผลจากภาพปกติ + กลับซ้าย-ขวา + กลับบน-ล่าง (ขอบอาคารเรียบและแม่นขึ้น)"""
    def sub(a, b):
        return (lambda f, m: progress(a + (b - a) * f, m)) if progress else None

    p = building_prob(rgb, valid, sub(0, 1 / 3), cancel)
    p += building_prob(np.ascontiguousarray(rgb[:, :, ::-1]), np.ascontiguousarray(valid[:, ::-1]), sub(1 / 3, 2 / 3), cancel)[:, ::-1]
    p += building_prob(np.ascontiguousarray(rgb[:, ::-1, :]), np.ascontiguousarray(valid[::-1, :]), sub(2 / 3, 1), cancel)[::-1, :]
    return p / 3


def building_polygons(prob: np.ndarray, transform, crs: str, th: float = 0.4, min_m2: float = 6.0) -> list[dict]:
    from rasterio.features import shapes
    from shapely.geometry import shape

    gsd = abs(transform.a)
    m = prob >= th
    m = ndimage.binary_opening(m, iterations=1)
    m = ndimage.binary_fill_holes(m)
    lab, n = ndimage.label(m)
    if n == 0:
        return []
    sizes = ndimage.sum(m, lab, np.arange(1, n + 1)) * gsd * gsd
    keep = np.zeros(n + 1, bool)
    keep[1:] = sizes >= min_m2
    m = keep[lab]
    feats = []
    for geom, _ in shapes(m.astype(np.uint8), mask=m, transform=transform, connectivity=8):
        g = shape(geom).simplify(gsd * 1.5, preserve_topology=True)
        if g.is_empty or g.area < min_m2:
            continue
        g = g.minimum_rotated_rectangle if g.area < 40 else g  # เพิงเล็กๆ → สี่เหลี่ยม
        feats.append({"kind": "building", "cls": "building", "name": BUILDING[0], "color": BUILDING[1],
                      "geom_utm": g, "area_m2": round(g.area, 1), "score": None})
    return feats


# ----------------------------------------------------------------------------
# ยานพาหนะ / เรือ (YOLO11-OBB)
# ----------------------------------------------------------------------------

def _yolo_names() -> dict:
    p = MODEL_DIR / "objects_yolo11s_obb_dota.json"
    return {int(k): v for k, v in json.loads(p.read_text(encoding="utf-8"))["names"].items()}


def _decode_obb(out: np.ndarray, conf: float, names: dict):
    """out: (20, N) = cx, cy, w, h, คะแนน 15 คลาส, มุม (เรเดียน)"""
    nc = len(names)
    scores = out[4:4 + nc]
    cls = scores.argmax(0)
    sc = scores.max(0)
    k = sc >= conf
    if not k.any():
        return np.zeros((0, 5)), np.zeros(0), np.zeros(0, int)
    box = np.vstack([out[0:4, k], out[4 + nc:4 + nc + 1, k]]).T  # cx,cy,w,h,angle
    return box, sc[k], cls[k]


def _obb_corners(b):
    cx, cy, w, h, a = b
    c, s = np.cos(a), np.sin(a)
    dx = np.array([-w, w, w, -w]) / 2
    dy = np.array([-h, -h, h, h]) / 2
    return np.stack([cx + dx * c - dy * s, cy + dx * s + dy * c], 1)


def _nms(polys, scores, iou_th=0.35):
    """NMS แบบหมุนได้ (ใช้ shapely)"""
    from shapely import STRtree

    order = np.argsort(-scores)
    keep = []
    tree = STRtree(polys)
    removed = np.zeros(len(polys), bool)
    for i in order:
        if removed[i]:
            continue
        keep.append(i)
        for j in tree.query(polys[i]):
            if j == i or removed[j]:
                continue
            inter = polys[i].intersection(polys[j]).area
            if inter <= 0:
                continue
            iou = inter / (polys[i].area + polys[j].area - inter)
            if iou > iou_th or inter / min(polys[i].area, polys[j].area) > 0.7:
                removed[j] = True
    return keep


def objects(rgb: np.ndarray, valid: np.ndarray, transform, conf: float = 0.35, progress=None, cancel=None) -> list[dict]:
    from shapely.geometry import Polygon

    sess = _session("objects_yolo11s_obb_dota.onnx")
    if sess is None:
        raise RuntimeError("ไม่พบโมเดลตรวจจับวัตถุ (models/objects_yolo11s_obb_dota.onnx)")
    names = _yolo_names()
    T, OV = 1024, 192
    step = T - OV
    _, H, W = rgb.shape
    ys = list(range(0, max(H - T, 0) + 1, step)) or [0]
    xs = list(range(0, max(W - T, 0) + 1, step)) or [0]
    if ys[-1] + T < H:
        ys.append(max(H - T, 0))
    if xs[-1] + T < W:
        xs.append(max(W - T, 0))
    coords = [(y, x) for y in ys for x in xs if valid[y:y + T, x:x + T].mean() > 0.02]
    polys, scores, clss = [], [], []
    for i, (y, x) in enumerate(coords):
        if cancel and cancel():
            raise Cancelled()
        tile = np.full((3, T, T), 114, np.uint8)
        t = rgb[:, y:y + T, x:x + T]
        tile[:, :t.shape[1], :t.shape[2]] = t
        out = sess.run(None, {sess.get_inputs()[0].name: tile[None].astype(np.float32) / 255.0})[0][0]
        box, sc, cl = _decode_obb(out, conf, names)
        for b, s, c in zip(box, sc, cl):
            name = names[int(c)]
            if name not in OBJ_TH or s < CONF_MIN.get(name, conf):
                continue
            # ขนาดจริง (เมตร) ต้องสมเหตุสมผลกับชนิดวัตถุ
            gsd = abs(transform.a)
            L = max(b[2], b[3]) * gsd
            lo, hi = SIZE_M.get(name, (0, 1e9))
            if not (lo <= L <= hi):
                continue
            # ไม่ใช่พืช (ยอดปาล์ม/ต้นไม้มักถูกทายเป็นเครื่องบิน/เฮลิคอปเตอร์)
            x0, x1 = int(max(b[0] - b[2] / 2, 0)), int(min(b[0] + b[2] / 2, T))
            y0, y1 = int(max(b[1] - b[3] / 2, 0)), int(min(b[1] + b[3] / 2, T))
            patch = tile[:, y0:y1, x0:x1].astype(np.float32)
            if patch.size and name != "bridge":
                r_, g_, b_ = patch[0].mean(), patch[1].mean(), patch[2].mean()
                if (2 * g_ - r_ - b_) / (r_ + g_ + b_ + 1e-6) > 0.06:
                    continue
            pts = _obb_corners(b) + np.array([x, y])
            cy_, cx_ = int(np.clip(b[1] + y, 0, H - 1)), int(np.clip(b[0] + x, 0, W - 1))
            if not valid[cy_, cx_]:
                continue
            polys.append(Polygon(pts))
            scores.append(float(s))
            clss.append(names[int(c)])
        if progress:
            progress((i + 1) / len(coords), f"AI ตรวจหายานพาหนะ/เรือ {i + 1}/{len(coords)}")
    if not polys:
        return []
    polys_a = np.array(polys, dtype=object)
    sc_a = np.array(scores)
    feats = []
    for c in sorted(set(clss)):
        idx = np.array([i for i, k in enumerate(clss) if k == c])
        keep = _nms(list(polys_a[idx]), sc_a[idx])
        for k in keep:
            i = idx[k]
            # พิกเซล → พิกัด UTM
            g = Polygon([transform * tuple(p) for p in np.asarray(polys_a[i].exterior.coords)])
            th, color = OBJ_TH[c]
            feats.append({"kind": "object", "cls": c, "name": th, "color": color, "geom_utm": g,
                          "area_m2": round(g.area, 1), "score": round(float(sc_a[i]), 2)})
    return feats


def finalize(feats: list[dict], crs: str) -> list[dict]:
    """เพิ่มพิกัด WGS84 + MGRS ให้แต่ละวัตถุ"""
    import shapely

    from .coords import describe, transformer

    blds = [f["geom_utm"] for f in feats if f["cls"] == "building"]
    if blds:
        roof = shapely.union_all(blds)
        feats = [f for f in feats if f["cls"] not in NOT_ON_ROOF
                 or f["geom_utm"].intersection(roof).area < 0.5 * max(f["geom_utm"].area, 1e-9)]
    tr = transformer(crs, 4326)
    for i, f in enumerate(feats, 1):
        g = f["geom_utm"]
        f["geom"] = shapely.transform(g, lambda xy: np.column_stack(tr.transform(xy[:, 0], xy[:, 1])))
        c = f["geom"].centroid
        f["center"] = describe(c.x, c.y)
        f["id"] = i
    return feats


def summary(feats: list[dict]) -> list[dict]:
    out = {}
    for f in feats:
        k = f["cls"]
        o = out.setdefault(k, {"cls": k, "name": f["name"], "color": f["color"], "count": 0, "area_m2": 0.0})
        o["count"] += 1
        o["area_m2"] += f["area_m2"]
    return sorted(out.values(), key=lambda r: -r["count"])
