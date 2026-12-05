"""ส่งออก KMZ (SuperOverlay) ขนาดเบา สำหรับ Google Earth Pro / Google Earth บนมือถือ

- ภาพ (โดรน / ดาวเทียม / แผนที่สแกน) → แบ่ง tile หลายระดับ (ซูมแล้วค่อยโหลดรายละเอียด)
  ใช้ไดรเวอร์ KMLSUPEROVERLAY ของ GDAL และปรับความละเอียดอัตโนมัติให้ไม่เกินขนาดไฟล์เป้าหมาย
- ข้อมูลจุด/รูปทรง: จุดเปลี่ยนแปลง, วัตถุที่ AI ตรวจพบ, หมุด, ข้อมูลจากมือถือ (GPX/KML/ภาพถ่าย), กริด MGRS
"""
from __future__ import annotations

import html
import shutil
import tempfile
import uuid
import zipfile
from pathlib import Path
from typing import Callable

import numpy as np
import rasterio
from rasterio.enums import Resampling
from rasterio.shutil import copy as rio_copy
from rasterio.vrt import WarpedVRT

from . import mgrs_grid


def _kml_color(hex_color: str, alpha: int = 255) -> str:
    h = hex_color.lstrip("#")
    r, g, b = h[0:2], h[2:4], h[4:6]
    return f"{alpha:02x}{b}{g}{r}"


def _read_rgba(src_path: str, gsd_deg: float):
    """อ่านภาพเป็น RGB uint8 + mask ในพิกัด EPSG:4326 ที่ความละเอียด gsd_deg → (data, mask, transform, w, h)"""
    from .drone import open_best

    with open_best(src_path, gsd_deg * 111320.0) as src:
        cmap = None
        if src.count == 1:
            try:
                cmap = src.colormap(1)
            except ValueError:
                cmap = None
        # ภาพ palette (แผนที่สแกนบางชนิด) ต้องใช้ nearest มิฉะนั้นค่าดัชนีสีจะเพี้ยน
        rs = Resampling.nearest if cmap else Resampling.average
        with WarpedVRT(src, crs="EPSG:4326", resampling=rs) as v0:
            b = v0.bounds
        w = max(1, int((b.right - b.left) / gsd_deg))
        h = max(1, int((b.top - b.bottom) / gsd_deg))
        tr = rasterio.transform.from_bounds(b.left, b.bottom, b.right, b.top, w, h)
        with WarpedVRT(src, crs="EPSG:4326", transform=tr, width=w, height=h, resampling=rs) as v:
            n = min(src.count, 3)
            if cmap:
                lut = np.zeros((256, 3), np.uint8)
                for k, c in cmap.items():
                    if 0 <= k < 256:
                        lut[k] = c[:3]
                data = np.moveaxis(lut[v.read(1).astype(np.uint8)], -1, 0)
            else:
                data = v.read(list(range(1, n + 1)) if n >= 3 else [1, 1, 1])
            mask = v.dataset_mask()
            if data.dtype != np.uint8:
                d = data.astype(np.float32)
                ok = mask > 0
                lo, hi = np.percentile(d[:, ok], [2, 98]) if ok.any() else (0, 1)
                data = np.clip((d - lo) / max(hi - lo, 1e-6) * 255, 0, 255).astype(np.uint8)
            # ขอบขาว/ดำรอบภาพ (โดรน / แผนที่สแกนที่หมุน) = โปร่งใส
            # เฉพาะส่วนที่ต่อเนื่องกับขอบภาพ → พื้นขาวในแผนที่ หรือหลังคาขาวในภาพโดรนไม่หายเป็นรู
            mask = np.where(_border_fill(data), 0, mask).astype(np.uint8)
    return data, mask, tr, w, h


def _raster_kmz(src_path: str, out_kmz: Path, gsd_deg: float, quality: int) -> int:
    """ทำ SuperOverlay (Google Earth Pro) ของภาพ 1 ภาพ ที่ความละเอียด gsd_deg (องศา/พิกเซล) → ขนาดไฟล์ (ไบต์)"""
    data, mask, tr, w, h = _read_rgba(src_path, gsd_deg)
    tmp = Path(tempfile.mkdtemp(prefix="bwkmz_"))
    try:
        gt = tmp / "src.tif"
        with rasterio.open(gt, "w", driver="GTiff", width=w, height=h, count=4, dtype="uint8",
                           crs="EPSG:4326", transform=tr) as d:
            d.write(data, [1, 2, 3])
            d.write(mask, 4)
            d.colorinterp = [rasterio.enums.ColorInterp.red, rasterio.enums.ColorInterp.green,
                             rasterio.enums.ColorInterp.blue, rasterio.enums.ColorInterp.alpha]
        rio_copy(str(gt), str(out_kmz), driver="KMLSUPEROVERLAY", FORMAT="AUTO", FIX_ANTIMERIDIAN="NO")
        # ลดคุณภาพ JPEG ภายในไม่รองรับโดยตรง → บีบซ้ำเฉพาะไฟล์ JPEG ในกรณีต้องการไฟล์เล็กมาก
        if quality < 75:
            _recompress(out_kmz, quality)
        return out_kmz.stat().st_size
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ขนาดแผ่นภาพสำหรับมือถือ: 512 (ทดสอบจริงบน Google Earth มือถือ 25 พ.ย. 2569 — แผ่น 1024 ที่เป็น PNG ~2 MB
# ทำให้บางแผ่นไม่แสดง เป็นช่องว่างกลางภาพ · แผ่น 512 ขึ้นครบ)
TILE_PX = 512


def _raster_tiles(src_path: str, out_kmz: Path, gsd_deg: float, quality: int) -> int:
    """โหมดมือถือ: หั่นภาพเป็นแผ่น GroundOverlay ระดับเดียว
    เขียน KMZ ชั่วคราวที่มี overlay.xml (ส่วนของ KML) + แผ่นภาพใน t/ → ขนาดไฟล์ (ไบต์)
    แอป Google Earth บนมือถือแสดง GroundOverlay ใน doc.kml ได้ แต่ SuperOverlay (NetworkLink+Region) ไม่ขึ้น
    """
    import io

    from PIL import Image

    data, mask, tr, w, h = _read_rgba(src_path, gsd_deg)
    left, top = tr.c, tr.f
    xml = []
    with zipfile.ZipFile(out_kmz, "w", zipfile.ZIP_STORED) as z:
        for r0 in range(0, h, TILE_PX):
            for c0 in range(0, w, TILE_PX):
                r1, c1 = min(r0 + TILE_PX, h), min(c0 + TILE_PX, w)
                m = mask[r0:r1, c0:c1]
                if not m.any():
                    continue
                rgb = np.moveaxis(data[:, r0:r1, c0:c1], 0, -1)
                b = io.BytesIO()
                if m.min() == 255:  # ทึบทั้งแผ่น → JPEG (เล็ก)
                    Image.fromarray(rgb, "RGB").save(b, "JPEG", quality=quality, optimize=True)
                    name = f"t/{r0 // TILE_PX}_{c0 // TILE_PX}.jpg"
                else:              # แผ่นขอบที่มีส่วนโปร่งใส → PNG
                    Image.fromarray(np.dstack([rgb, m]), "RGBA").save(b, "PNG", optimize=True)
                    name = f"t/{r0 // TILE_PX}_{c0 // TILE_PX}.png"
                z.writestr(name, b.getvalue())
                west, east = left + c0 * gsd_deg, left + c1 * gsd_deg
                north, south = top - r0 * gsd_deg, top - r1 * gsd_deg
                xml.append(f"<GroundOverlay><name>{r0 // TILE_PX}-{c0 // TILE_PX}</name><drawOrder>1</drawOrder>"
                           f"<Icon><href>{name}</href></Icon><LatLonBox><north>{north:.9f}</north>"
                           f"<south>{south:.9f}</south><east>{east:.9f}</east><west>{west:.9f}</west>"
                           f"</LatLonBox></GroundOverlay>")
        z.writestr("overlay.xml", "".join(xml).encode("utf-8"), compress_type=zipfile.ZIP_DEFLATED)
    return out_kmz.stat().st_size


def _border_fill(data: np.ndarray) -> np.ndarray:
    """พิกเซลขาวล้วน/ดำล้วนที่เชื่อมต่อกับขอบภาพ (พื้นที่นอกภาพ)"""
    from scipy import ndimage

    s = data.astype(np.int16).sum(0)
    out = np.zeros(s.shape, bool)
    for cand in (s >= 750, s <= 9):
        if not (cand[0].any() or cand[-1].any() or cand[:, 0].any() or cand[:, -1].any()):
            continue
        lab, _ = ndimage.label(cand)
        edge = np.unique(np.concatenate([lab[0], lab[-1], lab[:, 0], lab[:, -1]]))
        edge = edge[edge > 0]
        if edge.size:
            out |= np.isin(lab, edge)
        del lab
    return out


def _recompress(kmz: Path, quality: int) -> None:
    from PIL import Image
    import io

    tmp = kmz.with_suffix(".tmp")
    with zipfile.ZipFile(kmz) as zi, zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as zo:
        for it in zi.infolist():
            data = zi.read(it.filename)
            if it.filename.lower().endswith((".jpg", ".jpeg")):
                im = Image.open(io.BytesIO(data))
                b = io.BytesIO()
                im.convert("RGB").save(b, "JPEG", quality=quality, optimize=True)
                data = b.getvalue()
            zo.writestr(it, data)
    tmp.replace(kmz)


def raster_native_deg(path: str) -> tuple[float, tuple]:
    with rasterio.open(path) as s:
        with WarpedVRT(s, crs="EPSG:4326") as v:
            return abs(v.res[0]), tuple(v.bounds)


def fit_raster(path: str, budget_bytes: int | None, out: Path, progress=None, mode: str = "mobile") -> dict:
    """ทำภาพซ้อนให้ขนาดไม่เกินงบ (None = ความละเอียดเต็ม)
    mode: "mobile" = แผ่น GroundOverlay ระดับเดียว (แอปมือถือ) | "pro" = SuperOverlay หลายระดับ (Google Earth Pro)"""
    writer = _raster_tiles if mode == "mobile" else _raster_kmz
    native, b = raster_native_deg(path)
    area_px_native = (b[2] - b[0]) * (b[3] - b[1]) / native ** 2
    if budget_bytes is None:
        if progress:
            progress(0.0, "สร้างภาพซ้อน ความละเอียดเต็ม")
        gsd = native
        size = writer(path, out, gsd, 85)
        return {"size": size, "gsd_m": round(float(gsd) * 111320, 3), "quality": 85}
    # เริ่มจากการประมาณไบต์/พิกเซล: SuperOverlay ~0.30 (JPEG + พีระมิด), แผ่นเดียว ~0.25
    px = budget_bytes / (0.25 if mode == "mobile" else 0.30)
    gsd = max(native, native * np.sqrt(area_px_native / px))
    quality = 85
    size = 0
    for attempt in range(4):
        if progress:
            progress(attempt / 3, f"สร้างภาพซ้อน ความละเอียด {gsd * 111320:.2f} ม./พิกเซล"
                     + (" (ลองใหม่ให้ไฟล์เล็กลง)" if attempt else ""))
        size = writer(path, out, gsd, quality)
        if size <= budget_bytes:
            break
        gsd *= float(np.sqrt(size / budget_bytes)) * 1.05
        quality = max(60, quality - 8)
    return {"size": size, "gsd_m": round(float(gsd) * 111320, 3), "quality": quality}


# ----------------------------------------------------------------------------
# KML ของข้อมูลเวกเตอร์
# ----------------------------------------------------------------------------

# เส้น/พื้นที่ลอยเหนือพื้น 3 ม.: แอป Google Earth มือถือวาดเส้นที่ติดพื้น (clampToGround) ไว้ "ใต้" ภาพ
# GroundOverlay → ภาพโดรนบังเส้นกริด/เส้น/พื้นที่จนมองไม่เห็น (จุดยังเห็นเพราะเป็นไอคอนลอย)
VEC_ALT_M = 3.0
_SEG_DEG = 0.0005   # แบ่งเส้นให้มีจุดถี่ ~50 ม. เพื่อให้เส้นลอยตามระดับพื้นดิน ไม่มุดใต้เนิน
_ALT = "<altitudeMode>relativeToGround</altitudeMode>"


def _coords(seq, z: float = 0.0) -> str:
    return " ".join(f"{c[0]:.7f},{c[1]:.7f},{z:g}" for c in seq)


def _geom_kml(g) -> str:
    import shapely

    t = g.geom_type
    if t == "Point":
        return f"<Point><coordinates>{g.x:.7f},{g.y:.7f},0</coordinates></Point>"
    if t in ("LineString", "Polygon"):
        g = shapely.segmentize(g, _SEG_DEG)
    if t == "LineString":
        return f"<LineString>{_ALT}<coordinates>{_coords(g.coords, VEC_ALT_M)}</coordinates></LineString>"
    if t == "Polygon":
        ring = lambda r: f"<LinearRing><coordinates>{_coords(r.coords, VEC_ALT_M)}</coordinates></LinearRing>"  # noqa: E731
        inner = "".join(f"<innerBoundaryIs>{ring(r)}</innerBoundaryIs>" for r in g.interiors)
        return f"<Polygon>{_ALT}<outerBoundaryIs>{ring(g.exterior)}</outerBoundaryIs>{inner}</Polygon>"
    if hasattr(g, "geoms"):
        return "<MultiGeometry>" + "".join(_geom_kml(x) for x in g.geoms) + "</MultiGeometry>"
    return ""


def placemark(name: str, geom, color: str = "#ffcc00", desc: str = "", label_only: bool = False, width: float = 2.5,
              fill_alpha: int = 50, icon_scale: float = 0.9) -> str:
    sid = uuid.uuid4().hex[:8]
    c = _kml_color(color)
    style = (f'<Style id="s{sid}"><LineStyle><color>{c}</color><width>{width}</width></LineStyle>'
             f'<PolyStyle><color>{_kml_color(color, fill_alpha)}</color></PolyStyle>'
             f'<IconStyle><color>{c}</color><scale>{0 if label_only else icon_scale}</scale>'
             f'<Icon><href>http://maps.google.com/mapfiles/kml/shapes/placemark_circle.png</href></Icon></IconStyle>'
             f'<LabelStyle><scale>{0.9 if label_only or geom.geom_type == "Point" else 0}</scale></LabelStyle></Style>')
    return (f"<Placemark>{style}<name>{html.escape(name)}</name><styleUrl>#s{sid}</styleUrl>"
            f"<description><![CDATA[{desc}]]></description>{_geom_kml(geom)}</Placemark>")


def folder(name: str, items: list[str], visible: bool = True) -> str:
    return f"<Folder><name>{html.escape(name)}</name><visibility>{int(visible)}</visibility>{''.join(items)}</Folder>"


def mgrs_folder(bounds4326) -> str:
    w, s, e, n = bounds4326
    span_km = max(e - w, n - s) * 111
    step = 10_000 if span_km > 40 else (1_000 if span_km > 3 else 100)
    g = mgrs_grid.grid(w, s, e, n, step=step, max_lines=600)
    from shapely.geometry import shape

    items = []
    for f in g["features"]:
        k = f["properties"]["kind"]
        geom = shape(f["geometry"])
        if k in ("E", "N"):
            items.append(placemark(f["properties"]["label"], geom, "#ffff00", width=1.2))
        else:
            items.append(placemark(f["properties"]["label"], geom, "#ffff00", label_only=True))
    return folder(f"กริด MGRS {step // 1000 if step >= 1000 else step / 1000:g} กม.", items)


def build(out: Path, title: str, rasters: list[dict], folders_xml: list[str], files: dict[str, bytes] | None = None,
          budget_mb: float | None = 20, bounds4326=None, with_grid: bool = True,
          progress: Callable[[float, str], None] | None = None, mode: str = "mobile") -> dict:
    """รวมทุกอย่างเป็น KMZ เดียว

    rasters: [{"name", "path"}]  ภาพที่จะทำ SuperOverlay
    folders_xml: KML <Folder> ที่สร้างไว้แล้ว (จุดเปลี่ยนแปลง, วัตถุ, หมุด ...)
    files: ไฟล์แนบใน KMZ เช่น ภาพถ่ายภาคสนาม {"files/p1.jpg": bytes}
    """
    progress = progress or (lambda f, m: None)
    tmp = Path(tempfile.mkdtemp(prefix="bwkmz_"))
    info = []
    try:
        vec_bytes = sum(len(x) for x in folders_xml) + sum(len(v) for v in (files or {}).values())
        per = None
        if budget_mb and rasters:
            per = max(1_000_000, int((budget_mb * 1e6 * 0.97 - vec_bytes * 0.3) / len(rasters)))
        links = []
        for i, r in enumerate(rasters):
            progress(i / max(len(rasters), 1) * 0.9, f"สร้างภาพซ้อน (SuperOverlay): {r['name']}")
            k = tmp / f"r{i}.kmz"
            n = max(len(rasters), 1)
            res = fit_raster(r["path"], per, k, progress=lambda f, m, i=i, n=n, nm=r["name"]:
                             progress((i + f * 0.9) / n * 0.9, f"{nm}: {m}"), mode=mode)
            info.append({"name": r["name"], **res})
            links.append((i, r["name"], k))
        progress(0.92, "รวมไฟล์ KMZ")
        doc = ['<?xml version="1.0" encoding="UTF-8"?><kml xmlns="http://www.opengis.net/kml/2.2"><Document>',
               f"<name>{html.escape(title)}</name><open>1</open>"]
        if links:
            doc.append("<Folder><name>ภาพ</name><open>1</open>")
            for i, name, k in links:
                if mode == "mobile":
                    with zipfile.ZipFile(k) as zk:
                        ov = zk.read("overlay.xml").decode("utf-8").replace("<href>t/", f"<href>r{i}/t/")
                    doc.append(f"<Folder><name>{html.escape(name)}</name><visibility>1</visibility>{ov}</Folder>")
                else:
                    doc.append(f'<NetworkLink><name>{html.escape(name)}</name><visibility>1</visibility>'
                               f'<Link><href>r{i}/doc.kml</href></Link></NetworkLink>')
            doc.append("</Folder>")
        doc += folders_xml
        if with_grid and bounds4326:
            doc.append(mgrs_folder(bounds4326))
        doc.append("</Document></kml>")
        with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("doc.kml", "".join(doc).encode("utf-8"))
            for i, _, k in links:
                with zipfile.ZipFile(k) as zk:
                    for it in zk.infolist():
                        if it.filename == "overlay.xml":
                            continue
                        data = zk.read(it.filename)
                        name = it.filename
                        z.writestr(f"r{i}/{name}", data, compress_type=zipfile.ZIP_STORED
                                   if name.lower().endswith((".jpg", ".png")) else zipfile.ZIP_DEFLATED)
            for name, data in (files or {}).items():
                z.writestr(name, data, compress_type=zipfile.ZIP_STORED)
        progress(1.0, "เสร็จ")
        return {"path": str(out), "size_mb": round(out.stat().st_size / 1e6, 2), "rasters": info}
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
