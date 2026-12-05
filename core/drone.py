"""ภาพโดรน: ข้อมูลไฟล์, ขอบเขตภาพ, จัดตำแหน่ง 2 ห้วงเวลา (co-registration) และตรวจการเปลี่ยนแปลง

รองรับ Orthomosaic RGB GeoTIFF (ระบบพิกัดใดก็ได้, ขนาดหลาย GB) และ DSM (ความสูงพื้นผิว) ถ้ามี
"""
from __future__ import annotations

import datetime as dt
import re
import uuid
from pathlib import Path

import numpy as np
import rasterio
import shapely
from rasterio.enums import Resampling
from rasterio.transform import from_origin
from rasterio.vrt import WarpedVRT
from scipy import ndimage
from shapely.geometry import mapping, shape

from .change import CLASSES, Params, clean, elongated  # noqa: F401
from .coords import transformer, utm_epsg

MAX_PIX = 36e6   # จำนวนพิกเซลสูงสุดที่ใช้วิเคราะห์การเปลี่ยนแปลง (กันหน่วยความจำเต็ม)


# ----------------------------------------------------------------------------
# ข้อมูลไฟล์โดรน
# ----------------------------------------------------------------------------

def _guess_date(path: Path, tags: dict) -> str | None:
    for k in ("TIFFTAG_DATETIME", "DATETIME", "ACQUISITIONDATETIME"):
        v = tags.get(k)
        if v:
            m = re.search(r"(\d{4})[:\-/](\d{2})[:\-/](\d{2})", v)
            if m:
                return f"{m.group(1)}-{m.group(2)}-{m.group(3)}"
    m = re.search(r"(20\d{2})[-_]?(\d{2})[-_]?(\d{2})", path.stem)
    if m:
        try:
            return dt.date(int(m.group(1)), int(m.group(2)), int(m.group(3))).isoformat()
        except ValueError:
            pass
    return None


def info(path: str) -> dict:
    """อ่านข้อมูลภาพโดรน/DSM: ความละเอียด ขอบเขต (polygon ของพื้นที่ที่มีข้อมูลจริง) วันที่"""
    p = Path(path)
    with rasterio.open(p) as s:
        if s.crs is None:
            raise ValueError("ไฟล์นี้ไม่มีระบบพิกัด (ยังไม่ได้ geo-reference)")
        is_dsm = s.count == 1 and s.dtypes[0] in ("float32", "float64", "int16", "uint16", "int32")
        gsd = abs(s.res[0]) * (111320.0 if s.crs.is_geographic else 1.0)
        tags = s.tags()
        # ขอบเขตจากภาพย่อ
        sc = max(s.width, s.height) / 600
        w, h = max(1, int(s.width / sc)), max(1, int(s.height / sc))
        m = s.dataset_mask(out_shape=(h, w)) > 0
        if not is_dsm and s.count >= 3:
            a = s.read((1, 2, 3), out_shape=(3, h, w), resampling=Resampling.nearest).astype(np.int16).sum(0)
            m &= ~((a >= 750) | (a <= 9))
        tr = s.transform * s.transform.scale(s.width / w, s.height / h)
        crs = s.crs
        has_ovr = bool(s.overviews(1))
        size_mb = p.stat().st_size / 1e6
        count = s.count
    from rasterio.features import shapes

    m = ndimage.binary_opening(m, iterations=2)
    m = ndimage.binary_fill_holes(m)
    polys = [shape(g) for g, v in shapes(m.astype(np.uint8), mask=m, transform=tr)]
    if not polys:
        raise ValueError("ไม่พบพื้นที่ที่มีข้อมูลในภาพ")
    fp = shapely.union_all(polys).buffer(0)
    fp = max(fp.geoms, key=lambda g: g.area) if fp.geom_type == "MultiPolygon" else fp
    t4326 = transformer(crs, 4326)
    fp4326 = shapely.transform(fp.simplify(abs(tr.a) * 2), lambda xy: np.column_stack(t4326.transform(xy[:, 0], xy[:, 1])))
    c = fp4326.centroid
    epsg = utm_epsg(c.x, c.y)
    area = shapely.transform(fp4326, lambda xy: np.column_stack(transformer(4326, epsg).transform(xy[:, 0], xy[:, 1]))).area
    return {
        "id": uuid.uuid4().hex[:10],
        "path": str(p),
        "name": p.name,
        "kind": "dsm" if is_dsm else "ortho",
        "bands": count,
        "gsd": round(gsd, 4),
        "footprint": mapping(fp4326),
        "bounds": [[fp4326.bounds[1], fp4326.bounds[0]], [fp4326.bounds[3], fp4326.bounds[2]]],
        "area_km2": round(area / 1e6, 3),
        "date": _guess_date(p, tags),
        "has_overviews": has_ovr,
        "size_mb": round(size_mb, 1),
        "crs": str(crs),
    }


def display_path(path: str, work: Path) -> str:
    """ภาพใหญ่ที่ไม่มี overview → ทำสำเนา tiled + overview ไว้แสดงผล (ไฟล์ที่มี overview ใช้ตรงๆ)"""
    with rasterio.open(path) as s:
        if s.overviews(1) or max(s.width, s.height) <= 4096:
            return path
    from .gis_import import import_raster

    return import_raster(Path(path), work)["path"]


def shifted_vrt(path: str, dx: float, dy: float, work: Path) -> str:
    """สร้าง VRT ที่เลื่อนพิกัดภาพ dx, dy (เมตร ในระบบพิกัดของภาพ) — ไม่ต้องคัดลอกข้อมูล"""
    import xml.etree.ElementTree as ET

    from rasterio.shutil import copy as rio_copy

    out = work / f"aligned_{uuid.uuid4().hex[:8]}.vrt"
    rio_copy(path, str(out), driver="VRT")
    tree = ET.parse(out)
    gt = tree.getroot().find("GeoTransform")
    v = [float(x) for x in gt.text.split(",")]
    with rasterio.open(path) as s:
        if s.crs.is_geographic:
            dx, dy = dx / 111320.0, dy / 111320.0
    v[0] += dx
    v[3] += dy
    gt.text = ", ".join(f"{x:.12g}" for x in v)
    # ให้ VRT อ้างไฟล์ต้นฉบับด้วย path เต็ม
    for sf in tree.getroot().iter("SourceFilename"):
        if sf.get("relativeToVRT") == "1":
            sf.set("relativeToVRT", "0")
            sf.text = str(Path(path).resolve())
    tree.write(out)
    return str(out)


# ----------------------------------------------------------------------------
# อ่านภาพลงกริดเดียวกัน
# ----------------------------------------------------------------------------

def make_grid(aoi4326: dict, gsd: float):
    g = shape(aoi4326)
    epsg = utm_epsg(g.centroid.x, g.centroid.y)
    tr = transformer(4326, epsg)
    gu = shapely.transform(g, lambda xy: np.column_stack(tr.transform(xy[:, 0], xy[:, 1])))
    minx, miny, maxx, maxy = gu.bounds
    # ปรับ gsd ไม่ให้เกินจำนวนพิกเซลสูงสุด
    gsd = max(gsd, np.sqrt((maxx - minx) * (maxy - miny) / MAX_PIX))
    w = int(np.ceil((maxx - minx) / gsd))
    h = int(np.ceil((maxy - miny) / gsd))
    return {"crs": f"EPSG:{epsg}", "transform": from_origin(minx, maxy, gsd, gsd), "width": w, "height": h,
            "gsd": gsd, "geom_utm": gu, "bounds": (minx, miny, maxx, maxy)}


def open_best(path: str, target_gsd: float):
    """เปิดไฟล์ที่ระดับ overview ที่เหมาะกับความละเอียดที่ต้องการ (อ่านเร็วขึ้นมากกับภาพโดรนใหญ่)"""
    with rasterio.open(path) as s:
        native = abs(s.res[0]) * (111320.0 if s.crs and s.crs.is_geographic else 1.0)
        ovr = s.overviews(1)
    level = None
    for i, f in enumerate(ovr):
        if native * f <= target_gsd * 0.75:
            level = i
    return rasterio.open(path, OVERVIEW_LEVEL=level) if level is not None else rasterio.open(path)


def read_to_grid(path: str, grid: dict, bands=(1, 2, 3), resampling=Resampling.average, shift=(0.0, 0.0)):
    """อ่านภาพลงกริด (เลื่อนตำแหน่งตาม shift (dx,dy) เมตรได้) → (array float32, valid)"""
    dx, dy = shift
    tr = grid["transform"]
    if dx or dy:  # ภาพเลื่อนไป +dx → อ่านจากตำแหน่ง -dx
        tr = rasterio.Affine(tr.a, tr.b, tr.c - dx, tr.d, tr.e, tr.f - dy)
    with open_best(path, grid["gsd"]) as src:
        with WarpedVRT(src, crs=grid["crs"], transform=tr, width=grid["width"], height=grid["height"],
                       resampling=resampling, src_nodata=src.nodata) as v:
            idx = [b for b in bands if b <= src.count] or [1]
            a = v.read(idx).astype(np.float32)
            m = v.dataset_mask() > 0
            nod = src.nodata
    if nod is not None:
        m &= ~np.isclose(a[0], nod)
    if len(idx) >= 3 and a.max() <= 255:
        # ขอบขาว/ดำ "นอกภาพ" เท่านั้น (ต่อเนื่องกับขอบกริด) — หลังคาขาวกลางภาพต้องยังวิเคราะห์ได้
        from .kmz import _border_fill

        m &= ~_border_fill(a[:3])
    m = ndimage.binary_erosion(m, iterations=2)
    return a, m


# ----------------------------------------------------------------------------
# จัดตำแหน่ง 2 ห้วงเวลา (phase correlation บนภาพขอบ)
# ----------------------------------------------------------------------------

def _edges(gray: np.ndarray, valid: np.ndarray) -> np.ndarray:
    g = np.where(valid, gray, np.nan)
    fill = np.nanmean(g) if np.isfinite(g).any() else 0
    g = np.where(valid, gray, fill)
    g = ndimage.gaussian_filter(g, 1.0)
    e = np.hypot(ndimage.sobel(g, 0), ndimage.sobel(g, 1))
    e[~ndimage.binary_erosion(valid, iterations=3)] = 0
    return e


def phase_correlation(a: np.ndarray, b: np.ndarray) -> tuple[float, float, float]:
    """หาการเลื่อน (dy, dx) เป็นพิกเซลที่ทำให้ b ตรงกับ a พร้อมค่าความเชื่อมั่น (ความคมของยอด)"""
    h, w = a.shape
    win = np.outer(np.hanning(h), np.hanning(w))
    A = np.fft.fft2((a - a.mean()) * win)
    B = np.fft.fft2((b - b.mean()) * win)
    R = A * np.conj(B)
    R /= np.abs(R) + 1e-9
    r = np.fft.ifft2(R).real
    r = ndimage.gaussian_filter(r, 0.6, mode="wrap")
    py, px = np.unravel_index(np.argmax(r), r.shape)
    peak = r[py, px]
    conf = float(peak / (np.std(r) + 1e-9))

    def sub(c, n, get):
        l, m_, rr = get((c - 1) % n), get(c), get((c + 1) % n)
        d = (l - 2 * m_ + rr)
        return c + (0.5 * (l - rr) / d if abs(d) > 1e-12 else 0.0)

    fy = sub(py, h, lambda i: r[i, px])
    fx = sub(px, w, lambda j: r[py, j])
    if fy > h / 2:
        fy -= h
    if fx > w / 2:
        fx -= w
    return float(fy), float(fx), conf


def coregister(old_path: str, new_path: str, grid_aoi: dict, progress=None) -> dict:
    """หาการเลื่อนของภาพใหม่เทียบภาพเก่า (เมตร) แบบหยาบ → ละเอียด"""
    total_dx = total_dy = 0.0
    conf = 0.0
    for gsd in (2.0, 0.5):
        g = make_grid(grid_aoi, gsd)
        if g["width"] < 64 or g["height"] < 64:
            continue
        a, ma = read_to_grid(old_path, g)
        b, mb = read_to_grid(new_path, g, shift=(-total_dx, -total_dy))
        ea = _edges(a.mean(0), ma)
        eb = _edges(b.mean(0), mb)
        if gsd < 1.0:
            # แบ่งหลายช่องแล้วใช้ค่ากลาง (ทนต่อจุดที่เปลี่ยนแปลงจริง)
            shifts = []
            T = 512
            H, W = ea.shape
            for y in range(0, max(H - T, 0) + 1, T // 2):
                for x in range(0, max(W - T, 0) + 1, T // 2):
                    sa, sb = ea[y:y + T, x:x + T], eb[y:y + T, x:x + T]
                    if (sa > 0).mean() < 0.6 or (sb > 0).mean() < 0.6:
                        continue
                    sy, sx, c = phase_correlation(sa, sb)
                    if c > 8:
                        shifts.append((sy, sx, c))
            if shifts:
                s = np.array(shifts)
                sy, sx, conf = float(np.median(s[:, 0])), float(np.median(s[:, 1])), float(np.median(s[:, 2]))
            else:
                sy, sx, c = phase_correlation(ea, eb)
                conf = c
        else:
            sy, sx, conf = phase_correlation(ea, eb)
        # พิกเซล → เมตร (แกน y ของภาพกลับทิศกับ northing)
        total_dx += -sx * gsd
        total_dy += sy * gsd
        if progress:
            progress(1.0 if gsd < 1 else 0.5, f"จัดตำแหน่งภาพ: เลื่อน {total_dx:+.2f} ม. ตะวันออก, {total_dy:+.2f} ม. เหนือ")
    ok = conf > 8 and np.hypot(total_dx, total_dy) < 50
    return {"dx": round(total_dx, 3), "dy": round(total_dy, 3), "confidence": round(conf, 1), "ok": bool(ok)}


# ----------------------------------------------------------------------------
# ดัชนีจากภาพ RGB
# ----------------------------------------------------------------------------

def rgb_features(rgb: np.ndarray) -> dict:
    r, g, b = (rgb[i] / 255.0 for i in range(3))
    s = r + g + b + 1e-6
    return {
        "exg": (2 * g - r - b) / s,          # ความเขียว (พืช)
        "bright": s / 3,
        "sat": (np.max(rgb[:3], 0) - np.min(rgb[:3], 0)) / 255.0,
    }


def water_from_prior(rgb: np.ndarray, valid: np.ndarray, prior_water: np.ndarray) -> np.ndarray:
    """หาน้ำในภาพโดรน โดยใช้แผนที่น้ำจากดาวเทียม (10 ม.) เป็นตัวอย่างสอน แล้วจำแนกทุกพิกเซลด้วยสี

    ตัวอย่าง "น้ำแน่นอน" = กลางลำน้ำ (หดขอบเข้า), "ดินแน่นอน" = ห่างจากน้ำ
    → แบบจำลอง Gaussian 2 กลุ่ม (สี + ความเรียบของผิว) → เลือกกลุ่มที่น่าจะเป็นกว่า
    """
    if prior_water.sum() < 50:
        return np.zeros_like(valid)
    k = max(3, int(min(rgb.shape[1:]) * 0.01))
    sure_w = ndimage.binary_erosion(prior_water, iterations=k) & valid
    sure_l = ndimage.binary_erosion(~prior_water, iterations=k) & valid
    if sure_w.sum() < 50 or sure_l.sum() < 50:
        return prior_water & valid
    gray = rgb.mean(0)
    tex = np.sqrt(np.maximum(ndimage.uniform_filter(gray ** 2, 5) - ndimage.uniform_filter(gray, 5) ** 2, 0))
    feats = np.concatenate([rgb / 255.0, tex[None] / 50.0], 0).reshape(4, -1).T

    def fit(mask):
        x = feats[mask.ravel()]
        x = x[np.random.default_rng(0).choice(len(x), min(len(x), 50000), replace=False)]
        mu = x.mean(0)
        cov = np.cov(x.T) + np.eye(4) * 1e-4
        return mu, np.linalg.inv(cov), np.linalg.slogdet(cov)[1]

    def ll(p):
        mu, ic, ld = p
        d = feats - mu
        return -0.5 * (np.einsum("ij,jk,ik->i", d, ic, d) + ld)

    w = ll(fit(sure_w)) > ll(fit(sure_l))
    w = w.reshape(valid.shape) & valid
    w = ndimage.binary_opening(w, iterations=2)
    w = ndimage.binary_closing(w, iterations=2)
    # เก็บเฉพาะน้ำที่เชื่อมกับน้ำจากดาวเทียม (กันเงา/หลังคาสีเข้มถูกนับเป็นน้ำ)
    lab, n = ndimage.label(w)
    if n:
        near = ndimage.binary_dilation(prior_water, iterations=k * 3)
        keep = np.zeros(n + 1, bool)
        keep[np.unique(lab[near & w])] = True
        keep[0] = False
        w = keep[lab]
    return w


# ----------------------------------------------------------------------------
# ตรวจการเปลี่ยนแปลง โดรน ↔ โดรน
# ----------------------------------------------------------------------------

def classify_pair(old_rgb, new_rgb, valid, gsd, p: Params | None = None, dz=None,
                  water_old=None, water_new=None, bld_old=None, bld_new=None) -> np.ndarray:
    """จำแนกการเปลี่ยนแปลงจากภาพ RGB 2 ห้วง (+ DSM ต่าง, น้ำ, อาคาร ถ้ามี) → ประเภทตาม CLASSES"""
    p = p or Params()
    s = 1.0 / max(p.sensitivity, 0.1)
    sig = max(0.5, 0.5 / gsd)  # ปรับเรียบระดับ ~0.5 ม.
    # ไม่ปรับ histogram (ภาพต่างฤดู/พื้นที่เปลี่ยนมากจะทำให้สัญญาณหาย) ใช้ดัชนีอัตราส่วนแทน
    o = rgb_features(ndimage.gaussian_filter(old_rgb, (0, sig, sig)))
    n = rgb_features(ndimage.gaussian_filter(new_rgb, (0, sig, sig)))
    k = float(np.median(n["bright"][valid]) / max(np.median(o["bright"][valid]), 1e-3)) if valid.any() else 1.0
    d_exg = n["exg"] - o["exg"]
    d_br = n["bright"] - o["bright"] * k          # ชดเชยความสว่างรวมที่ต่างกัน (แสง/กล้อง)
    veg_o, veg_n = o["exg"] > 0.05, n["exg"] > 0.05
    cls = np.zeros(valid.shape, np.uint8)

    # ความผิดปกติ: การเปลี่ยนแปลงสี/ความสว่างที่ใหญ่ผิดปกติเมื่อเทียบทั้งภาพ
    z = np.zeros(valid.shape, np.float32)
    for d in (d_exg, d_br):
        v = d[valid]
        mad = np.median(np.abs(v - np.median(v))) * 1.4826 + 1e-6
        z += ((d - np.median(v)) / mad) ** 2
    z = ndimage.gaussian_filter(np.sqrt(z / 2), sig)
    cls[(z > 6.0 * s) & valid] = 6

    # เกษตร: ไถพรวน/เปิดหน้าดิน (ดินโล่ง → ดินโล่งที่สว่าง/สีต่างไป) หรือ พืชขึ้นใหม่
    till = ~veg_o & ~veg_n & (d_exg < -0.04 * s) & (d_br > 0.05 * s)
    grow = (o["exg"] < 0.03) & (n["exg"] > 0.10) & (d_exg > 0.08 * s)
    cls[till | grow] = 4
    clearing = (o["exg"] > 0.06) & (n["exg"] < 0.02) & (d_exg < -0.07 * s)
    if dz is not None:
        clearing |= veg_o & (dz < -2.0 * s)       # ต้นไม้ถูกตัด (ความสูงลด)
    cls[clearing] = 1
    trail_c = (d_exg < -0.04 * s) & (d_br > 0.03 * s) & ~veg_n
    trail = elongated(trail_c, min_len_px=15.0 / gsd, min_ratio=5.0, max_width_px=8.0 / gsd) & ~clearing
    cls[trail] = 5
    # อาคาร: เทียบโดยเผื่อขอบ ~1 ม. (ขอบหลังคาที่ AI ตีต่างกันเล็กน้อยไม่นับเป็นการเปลี่ยนแปลง)
    r_px = 2 * max(1, int(round(1.0 / gsd))) + 1
    bld_new_rule = bld_old_rule = None
    if bld_old is not None and bld_new is not None:
        bld_new_rule = (bld_new > 0.5) & (ndimage.maximum_filter(bld_old, size=r_px) < 0.25)
        bld_old_rule = (bld_old > 0.5) & (ndimage.maximum_filter(bld_new, size=r_px) < 0.25)
    # รื้อถอน / สิ่งปลูกสร้างหายไป (ไม่ใช่ต้นไม้ถูกตัด ซึ่งเป็นประเภท "ถางป่า")
    removed = np.zeros(valid.shape, bool)
    if dz is not None:
        removed |= (dz < -2.0 * s) & ~veg_o
        if bld_old_rule is not None:
            removed |= bld_old_rule & (dz < -1.0)
    elif bld_old_rule is not None:
        removed |= bld_old_rule & ~veg_n
    cls[removed] = 8
    built = np.zeros(valid.shape, bool)
    if dz is not None:
        built |= (dz > 2.0 * s) & ~veg_n & (n["bright"] > 0.15)
        # AI บอกว่าเป็นอาคารใหม่ ต้องมีความสูงเพิ่มขึ้นจริงด้วย (AI มักเข้าใจดินโล่งสีน้ำตาลผิดเป็นหลังคา)
        if bld_new_rule is not None:
            built |= bld_new_rule & (dz > 1.0)
    elif bld_new_rule is not None:
        built |= bld_new_rule
    cls[built] = 2
    if water_old is not None and water_new is not None:
        cls[water_new & ~water_old] = 3
        cls[water_old & ~water_new] = 7
    cls[~valid] = 0
    return clean(cls, p, res=gsd)


def dsm_diff(old_dsm: str, new_dsm: str, grid: dict, shift=(0.0, 0.0)) -> np.ndarray | None:
    """ความสูงที่เปลี่ยน (ม.) ปรับค่าเฉลี่ยให้พื้นที่ส่วนใหญ่เป็น 0 (DSM คนละครั้งอาจมีระดับต่างกัน)"""
    a, ma = read_to_grid(old_dsm, grid, bands=(1,), resampling=Resampling.bilinear)
    b, mb = read_to_grid(new_dsm, grid, bands=(1,), resampling=Resampling.bilinear, shift=shift)
    m = ma & mb & (np.abs(a[0]) < 9000) & (np.abs(b[0]) < 9000)
    if m.mean() < 0.05:
        return None
    a, b = a[0], b[0]
    d = b - a
    # ลบความเอียง/ระดับต่างแบบช้าๆ: ค่ามัธยฐานรายช่อง ~5 ม. แล้วกรองมัธยฐาน ~35 ม.
    # (เดิม median_filter ขนาด 75 บนภาพเต็ม ใช้ ~200 วินาที → แบบช่องใช้ < 2 วินาที)
    cell = max(4, int(round(5.0 / grid["gsd"])))
    H, W = d.shape
    hh, ww = -(-H // cell), -(-W // cell)
    pad = np.full((hh * cell, ww * cell), np.nan, np.float32)
    pad[:H, :W] = np.where(m, d, np.nan)
    import warnings

    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)  # ช่องที่ไม่มีข้อมูลเลย → nan (เติมด้านล่าง)
        coarse = np.nanmedian(pad.reshape(hh, cell, ww, cell), axis=(1, 3))
    coarse[np.isnan(coarse)] = np.nanmedian(coarse) if np.isfinite(coarse).any() else 0.0
    coarse = ndimage.median_filter(coarse, size=7)
    bias = ndimage.zoom(coarse, (hh * cell / hh, ww * cell / ww), order=1)[:H, :W]
    b = b - bias
    # ทนต่อการเหลื่อมเล็กน้อยที่ขอบอาคาร/ต้นไม้ (ความสูงชันมาก แค่ 5 ซม. ก็ต่างหลายเมตร):
    # สูงขึ้น = สูงกว่าค่าสูงสุดของภาพเก่าในรัศมี ~0.5 ม. · ต่ำลง = ต่ำกว่าค่าต่ำสุดในรัศมีเดียวกัน
    a = np.where(m, a, np.nan)
    fill = float(np.nanmedian(a)) if np.isfinite(a).any() else 0.0
    a = np.nan_to_num(a, nan=fill)
    k = 2 * max(1, int(round(0.5 / grid["gsd"]))) + 1
    up = b - ndimage.maximum_filter(a, size=k)
    down = b - ndimage.minimum_filter(a, size=k)
    d = np.where(up > 0, up, np.where(down < 0, down, 0.0))
    d[~m] = 0
    return d.astype(np.float32)
