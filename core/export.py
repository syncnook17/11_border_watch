"""ส่งออกผลงาน: GeoTIFF, Shapefile, KML, PNG (LINE), PDF

หมายเหตุ: ข้อความภาษาไทยใน PNG/PDF วาดโดยหน้าจอโปรแกรม (WebView2 จัดสระ/วรรณยุกต์ไทยถูกต้อง)
แล้วส่งภาพมาให้ส่วนนี้บันทึกเป็นไฟล์
"""
from __future__ import annotations

import base64
import io
import shutil
from pathlib import Path

import numpy as np
import rasterio
import shapely

FIELDS = ["id", "type", "type_th", "area_rai", "lat", "lon", "utm", "mgrs"]


def _feature_table(feats: list[dict]):
    cols = {
        "id": np.array([f["id"] for f in feats], np.int32),
        "type": np.array([f["cls"] if isinstance(f["cls"], int) else 0 for f in feats], np.int32),
        "type_th": np.array([f["name"] for f in feats], object),
        "area_rai": np.array([f.get("area_rai", f.get("area_m2", 0) / 1600) for f in feats], np.float64),
        "lat": np.array([f["center"]["lat"] for f in feats], np.float64),
        "lon": np.array([f["center"]["lon"] for f in feats], np.float64),
        "utm": np.array([f["center"]["utm"] for f in feats], object),
        "mgrs": np.array([f["center"]["mgrs"] for f in feats], object),
    }
    return [cols[k] for k in FIELDS]


def write_vectors(feats: list[dict], out_dir: Path, base: str, suffix: str = "change") -> list[Path]:
    import pyogrio.raw as raw

    out = []
    if not feats:
        return out
    geoms = shapely.to_wkb(np.array([shapely.geometry.shape(shapely.geometry.mapping(f["geom"])) for f in feats], object))
    fields = _feature_table(feats)
    # Shapefile (WGS84, UTF-8 + .cpg)
    shp = out_dir / f"{base}_{suffix}.shp"
    raw.write(str(shp), geometry=geoms, field_data=fields, fields=FIELDS, crs="EPSG:4326",
              driver="ESRI Shapefile", geometry_type="MultiPolygon", promote_to_multi=True, encoding="UTF-8")
    out.append(shp)
    # KML (เปิดใน Google Earth / มือถือได้)
    kml = out_dir / f"{base}_{suffix}.kml"
    names = np.array([f"#{f['id']} {f['name']}" for f in feats], object)
    descs = np.array([f"{f.get('area_rai', f.get('area_m2', 0) / 1600):.2f} ไร่ | MGRS {f['center']['mgrs']} | {f['center']['latlon']}" for f in feats], object)
    raw.write(str(kml), geometry=geoms, field_data=[names, descs] + fields, fields=["Name", "Description"] + FIELDS,
              crs="EPSG:4326", driver="KML", geometry_type="MultiPolygon", promote_to_multi=True)
    _style_kml(kml, feats)
    out.append(kml)
    return out


def _style_kml(kml: Path, feats: list[dict]) -> None:
    """ใส่สีให้ placemark ตามสีของแต่ละประเภท"""
    txt = kml.read_text(encoding="utf-8")
    colors = sorted({f["color"] for f in feats})
    sid = {c: f"c{i}" for i, c in enumerate(colors)}
    styles = []
    for c in colors:
        hx = c.lstrip("#")
        r, g, b = hx[0:2], hx[2:4], hx[4:6]
        styles.append(
            f'<Style id="{sid[c]}"><LineStyle><color>ff{b}{g}{r}</color><width>2</width></LineStyle>'
            f"<PolyStyle><color>55{b}{g}{r}</color></PolyStyle></Style>"
        )
    i = txt.find(">", txt.find("<Document")) + 1
    txt = txt[:i] + "".join(styles) + txt[i:]
    # ผูก style กับ placemark ตามลำดับ
    parts = txt.split("<Placemark")
    for k in range(1, len(parts)):
        if k - 1 < len(feats):
            j = parts[k].find(">") + 1
            parts[k] = parts[k][:j] + f"<styleUrl>#{sid[feats[k - 1]['color']]}</styleUrl>" + parts[k][j:]
    kml.write_text("<Placemark".join(parts), encoding="utf-8")


def write_rasters(job, out_dir: Path, base: str) -> list[Path]:
    """คัดลอกภาพผลลัพธ์ที่โปรแกรมสร้าง (ไม่คัดลอกไฟล์ภาพโดรนต้นฉบับที่อาจใหญ่หลาย GB)"""
    from .paths import WORK_DIR

    def ours(p):
        return p and Path(p).exists() and Path(p).suffix == ".tif" and Path(p).resolve().parent == WORK_DIR.resolve()

    out = []
    for key in ("old", "new"):
        for fk, label in ((f"sr_{key}", f"{key}_SR2.5m_RGBN"), (f"rgb_{key}", f"{key}_RGB_display")):
            p = job.files.get(fk)
            if ours(p):
                dst = out_dir / f"{base}_{label}.tif"
                shutil.copyfile(p, dst)
                out.append(dst)
    p = job.files.get("change")
    if ours(p):
        dst = out_dir / f"{base}_change_class10m.tif"
        shutil.copyfile(p, dst)
        out.append(dst)
    return out


def write_change_raster(cls: np.ndarray, grid, path: Path) -> Path:
    from .change import CLASSES

    with rasterio.open(path, "w", driver="GTiff", width=grid.width, height=grid.height, count=1,
                       dtype="uint8", crs=grid.crs, transform=grid.transform, nodata=0,
                       compress="deflate") as dst:
        dst.write(cls, 1)
        cmap = {0: (0, 0, 0, 0)}
        for c, info in CLASSES.items():
            h = info["color"].lstrip("#")
            cmap[c] = (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16), 255)
        dst.write_colormap(1, cmap)
    return path


def decode_data_url(data_url: str) -> bytes:
    return base64.b64decode(data_url.split(",", 1)[1])


def write_png(data_url: str, path: Path) -> Path:
    path.write_bytes(decode_data_url(data_url))
    return path


def write_pdf(page_data_urls: list[str], path: Path) -> Path:
    """หน้ารายงาน (ภาพ A4 ที่หน้าจอวาดไว้) → PDF"""
    from PIL import Image
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.utils import ImageReader
    from reportlab.pdfgen import canvas

    c = canvas.Canvas(str(path), pagesize=A4)
    c.setTitle("รายงานการเปลี่ยนแปลงพื้นที่ชายแดน")
    c.setAuthor("S.BorderWatch · RAVEN UAV TEAM กองกำลังสุรศักดิ์มนตรี")
    W, H = A4
    for du in page_data_urls:
        img = Image.open(io.BytesIO(decode_data_url(du))).convert("RGB")
        buf = io.BytesIO()
        img.save(buf, "JPEG", quality=88)
        buf.seek(0)
        c.drawImage(ImageReader(buf), 0, 0, W, H)
        c.showPage()
    c.save()
    return path
