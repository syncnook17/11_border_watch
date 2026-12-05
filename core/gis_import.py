"""นำเข้าข้อมูล GIS ของผู้ใช้

ภาพ (raster): GeoTIFF (.tif/.tiff), JPEG2000 (.jp2), JPG/PNG ที่มี world file (.jgw/.pgw/.wld)
เวกเตอร์:     Shapefile (.shp หรือ .zip), GeoJSON, KML, KMZ, GeoPackage
ข้อมูลมือถือ:  GPX (เส้นทาง/จุด), CSV (ละติจูด/ลองจิจูด หรือ MGRS), ภาพถ่ายที่มีพิกัด GPS (JPG)
ไม่รองรับ:    ECW, MrSID (ติดลิขสิทธิ์) → แนะนำให้แปลงเป็น GeoTIFF ก่อน
"""
from __future__ import annotations

import re
import uuid
import zipfile
from pathlib import Path

import numpy as np
import rasterio
import shapely
from rasterio.enums import Resampling
from rasterio.shutil import copy as rio_copy
from rasterio.warp import transform_bounds

from .coords import transformer

RASTER_EXT = {".tif", ".tiff", ".jp2", ".jpg", ".jpeg", ".png", ".img", ".vrt"}
VECTOR_EXT = {".shp", ".geojson", ".json", ".kml", ".kmz", ".gpkg", ".zip", ".gpx"}
PHOTO_EXT = {".jpg", ".jpeg", ".png"}
WORLD_EXT = {".jgw", ".jpgw", ".pgw", ".pngw", ".wld", ".tfw"}
SIDECAR_EXT = {".shx", ".dbf", ".prj", ".cpg", ".qix", ".sbn", ".sbx", ".jgw", ".pgw", ".wld", ".tfw", ".aux", ".xml", ".ovr"}
UNSUPPORTED = {
    ".ecw": "ไฟล์ ECW",
    ".sid": "ไฟล์ MrSID",
}

CRS_CHOICES = {
    "EPSG:4326": "WGS84 ละติจูด/ลองจิจูด",
    "EPSG:32647": "WGS84 UTM โซน 47N",
    "EPSG:32648": "WGS84 UTM โซน 48N",
    "EPSG:24047": "Indian 1975 UTM โซน 47N",
    "EPSG:24048": "Indian 1975 UTM โซน 48N",
}

LABEL_HINTS = re.compile(r"(sheet|ระวาง|map|name|ชื่อ|no|num|label|id)", re.I)


class ImportError_(Exception):
    """ข้อผิดพลาดที่แสดงให้ผู้ใช้เห็นเป็นภาษาไทย"""


class NeedCRS(Exception):
    pass


def normalize_paths(paths: list[str]) -> list[Path]:
    """ผู้ใช้อาจเลือกไฟล์ประกอบ (.dbf .shx ...) มาด้วย → เก็บเฉพาะไฟล์หลัก"""
    out = []
    seen = set()
    for p in map(Path, paths):
        ext = p.suffix.lower()
        if ext in SIDECAR_EXT:
            shp = p.with_suffix(".shp")
            if ext in {".shx", ".dbf", ".prj", ".cpg"} and shp.exists():
                p = shp
            else:
                continue
        if p in seen:
            continue
        seen.add(p)
        out.append(p)
    return out


def import_file(path: Path, work: Path, crs_override: str | None = None, progress=None) -> list[dict]:
    ext = path.suffix.lower()
    if ext in UNSUPPORTED:
        raise ImportError_(
            f"{UNSUPPORTED[ext]} ยังเปิดในโปรแกรมนี้ไม่ได้ (ติดลิขสิทธิ์ผู้ผลิต)\n"
            "กรุณาแปลงเป็น GeoTIFF ก่อน เช่น ใน QGIS: คลิกขวาที่ชั้นข้อมูล → Export → Save As… → รูปแบบ GeoTIFF"
        )
    if not path.exists():
        raise ImportError_(f"ไม่พบไฟล์ {path}")
    if ext == ".csv":
        return [import_csv(path)]
    if ext in PHOTO_EXT and not _has_worldfile(path):
        return [import_photos([path], work)]
    if ext in RASTER_EXT:
        return [import_raster(path, work, crs_override, progress)]
    if ext in VECTOR_EXT:
        return import_vector(path)
    raise ImportError_(f"ไม่รู้จักชนิดไฟล์ {ext}")


# ----------------------------------------------------------------------------
# Raster
# ----------------------------------------------------------------------------

def import_raster(path: Path, work: Path, crs_override: str | None = None, progress=None) -> dict:
    progress = progress or (lambda f, m: None)
    progress(0.05, "อ่านข้อมูลภาพ")
    with rasterio.open(path) as src:
        crs = src.crs
        if crs_override:
            crs = rasterio.crs.CRS.from_user_input(crs_override)
        if crs is None:
            if src.transform.is_identity:
                raise ImportError_("ภาพนี้ไม่มีพิกัด (ยังไม่ได้ทำ geo-reference) จึงวางบนแผนที่ไม่ได้")
            raise NeedCRS()
        if src.transform.is_identity and not src.gcps[0]:
            raise ImportError_("ภาพนี้ไม่มีพิกัด (ยังไม่ได้ทำ geo-reference) จึงวางบนแผนที่ไม่ได้")
        count, dtype = src.count, src.dtypes[0]
        has_cmap = False
        try:
            src.colormap(1)
            has_cmap = True
        except ValueError:
            pass
        ci = [c.name for c in src.colorinterp]

    lid = uuid.uuid4().hex[:10]
    # ไฟล์ที่มี overview อยู่แล้ว (เช่น ภาพโดรนจาก ODM/Pix4D) ใช้ไฟล์เดิมเลย ไม่ต้องคัดลอกหลาย GB
    with rasterio.open(path) as s0:
        ready = bool(s0.overviews(1)) and s0.crs is not None and not crs_override and not has_cmap
    if ready:
        return _raster_layer(lid, path, path, count, dtype, has_cmap, ci)
    # ทำสำเนาแบบ tiled + overviews (เปิดเร็วตอนซูม) ในโฟลเดอร์งาน
    out = work / f"imp_{lid}.tif"
    opts = dict(driver="GTiff", TILED="YES", COMPRESS="DEFLATE", BIGTIFF="IF_SAFER")
    if dtype == "uint8" and count == 3 and not has_cmap:
        # ภาพสี 3 แบนด์ (เช่น แผนที่สแกน) → บีบอัด JPEG ให้ไฟล์เล็กและเปิดเร็ว
        opts.update(COMPRESS="JPEG", PHOTOMETRIC="YCBCR", JPEG_QUALITY="90")
    try:
        progress(0.15, "คัดลอกและบีบอัดภาพ (ภาพใหญ่อาจใช้เวลาหลายนาที)")
        rio_copy(str(path), str(out), **opts)
    except Exception:  # noqa: BLE001
        rio_copy(str(path), str(out), driver="GTiff", TILED="YES", COMPRESS="DEFLATE", BIGTIFF="IF_SAFER")
    progress(0.65, "สร้างภาพย่อสำหรับซูม (overview)")
    with rasterio.open(out, "r+") as dst:
        if crs_override or dst.crs is None:
            dst.crs = crs
        f = [x for x in (2, 4, 8, 16, 32, 64) if max(dst.width, dst.height) / x >= 128]
        if f:
            dst.build_overviews(f, Resampling.nearest if has_cmap else Resampling.average)
    return _raster_layer(lid, path, out, count, dtype, has_cmap, ci)


def _raster_layer(lid, path: Path, out: Path, count, dtype, has_cmap, ci) -> dict:
    with rasterio.open(out) as dst:
        b = transform_bounds(dst.crs, "EPSG:4326", *dst.bounds)
    layer = {"indexes": None, "colormap": None, "rescale": None}
    if has_cmap:
        with rasterio.open(out) as s:
            layer["colormap"] = {k: tuple(v) for k, v in s.colormap(1).items()}
        layer["indexes"] = (1,)
    elif count >= 3:
        layer["indexes"] = (1, 2, 3)
    else:
        layer["indexes"] = (1,)
    if dtype != "uint8" and not has_cmap:
        with rasterio.open(out) as s:
            ovr = s.read(layer["indexes"], out_shape=(len(layer["indexes"]), 512, 512), masked=True)
            v = ovr.compressed() if np.ma.isMaskedArray(ovr) else ovr.ravel()
            lo, hi = np.percentile(v, [2, 98]) if v.size else (0, 255)
            layer["rescale"] = [(float(lo), float(hi))] * len(layer["indexes"])

    return {
        "id": lid,
        "type": "raster",
        "name": path.name,
        "path": str(out),
        "bounds": [[b[1], b[0]], [b[3], b[2]]],
        "render": layer,
        "colorinterp": ci,
    }


# ----------------------------------------------------------------------------
# Vector
# ----------------------------------------------------------------------------

def _has_worldfile(path: Path) -> bool:
    return any(path.with_suffix(e).exists() for e in WORLD_EXT) or Path(str(path) + ".aux.xml").exists()


def _point_layer(name: str, feats: list, fields: list[str], label: str | None, kind: str = "vector") -> dict:
    xs = [f["geometry"]["coordinates"][0] for f in feats]
    ys = [f["geometry"]["coordinates"][1] for f in feats]
    return {"id": uuid.uuid4().hex[:10], "type": "vector", "kind": kind, "name": name, "fields": fields,
            "label_field": label, "geometry_type": "Point",
            "bounds": [[min(ys), min(xs)], [max(ys), max(xs)]],
            "geojson": {"type": "FeatureCollection", "features": feats}, "count": len(feats)}


def import_csv(path: Path) -> dict:
    """CSV จากมือถือ/GPS: คอลัมน์ lat/lon (latitude/longitude/ละติจูด/ลองจิจูด/y/x) หรือคอลัมน์ MGRS"""
    import csv

    from .coords import parse

    raw = path.read_bytes()
    text = None
    for enc in ("utf-8-sig", "cp874"):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    rows = list(csv.DictReader((text or "").splitlines()))
    if not rows:
        raise ImportError_("ไฟล์ CSV ว่างเปล่า")
    cols = list(rows[0].keys())
    low = {c: (c or "").strip().lower() for c in cols}
    latc = next((c for c in cols if low[c] in ("lat", "latitude", "ละติจูด", "y", "lat_dd")), None)
    lonc = next((c for c in cols if low[c] in ("lon", "lng", "long", "longitude", "ลองจิจูด", "x", "lon_dd")), None)
    mgc = next((c for c in cols if "mgrs" in low[c] or "พิกัด" in low[c]), None)
    if not ((latc and lonc) or mgc):
        raise ImportError_("ไม่พบคอลัมน์พิกัดใน CSV (ต้องมี lat/lon หรือ MGRS)")
    feats = []
    for r in rows:
        try:
            if latc and lonc and r.get(latc) and r.get(lonc):
                lat, lon = float(r[latc]), float(r[lonc])
            else:
                lon, lat = parse(r[mgc])
        except (ValueError, TypeError, KeyError):
            continue
        feats.append({"type": "Feature", "geometry": {"type": "Point", "coordinates": [lon, lat]}, "properties": dict(r)})
    if not feats:
        raise ImportError_("อ่านพิกัดจาก CSV ไม่ได้เลย")
    label = next((c for c in cols if LABEL_HINTS.search(c or "") and c not in (latc, lonc)), None)
    return _point_layer(path.name, feats, cols, label)


def _exif_gps(path: Path):
    from PIL import ExifTags, Image

    with Image.open(path) as im:
        ex = im.getexif()
        gps = ex.get_ifd(ExifTags.IFD.GPSInfo) if ex else None
        when = ex.get(306) if ex else None  # DateTime
        if not gps or 2 not in gps or 4 not in gps:
            return None

        def dms(v):
            d, m, s = (float(x) for x in v)
            return d + m / 60 + s / 3600

        lat = dms(gps[2]) * (-1 if gps.get(1) == "S" else 1)
        lon = dms(gps[4]) * (-1 if gps.get(3) == "W" else 1)
        alt = round(float(gps[6]), 1) if 6 in gps else None
        direction = round(float(gps[17]), 1) if 17 in gps else None
        thumb = im.copy()
        thumb.thumbnail((640, 640))
        return lat, lon, alt, direction, when, thumb


def import_photos(paths: list[Path], work: Path) -> dict:
    """ภาพถ่ายภาคสนามจากมือถือที่มีพิกัด GPS → จุดบนแผนที่ (คลิกดูภาพได้)"""
    from .coords import describe

    feats, skipped = [], []
    pdir = work / "photos"
    pdir.mkdir(parents=True, exist_ok=True)
    for p in paths:
        try:
            r = _exif_gps(p)
        except Exception:  # noqa: BLE001
            r = None
        if not r:
            skipped.append(p.name)
            continue
        lat, lon, alt, direction, when, thumb = r
        pid = uuid.uuid4().hex[:10]
        thumb.convert("RGB").save(pdir / f"{pid}.jpg", "JPEG", quality=85)
        c = describe(lon, lat)
        feats.append({"type": "Feature", "geometry": {"type": "Point", "coordinates": [lon, lat]},
                      "properties": {"ชื่อไฟล์": p.name, "เวลา": when, "MGRS": c["mgrs"], "ความสูง (ม.)": alt,
                                     "ทิศกล้อง (องศา)": direction, "photo": f"/photo/{pid}.jpg", "_photo_id": pid}})
    if not feats:
        raise ImportError_("ภาพถ่ายไม่มีพิกัด GPS (เปิด 'ตำแหน่ง' ในกล้องมือถือก่อนถ่าย)" +
                           (f": {', '.join(skipped[:5])}" if skipped else ""))
    lay = _point_layer(f"ภาพถ่ายภาคสนาม ({len(feats)} ภาพ)", feats,
                       ["ชื่อไฟล์", "เวลา", "MGRS", "ความสูง (ม.)", "ทิศกล้อง (องศา)"], "ชื่อไฟล์", kind="photos")
    lay["skipped"] = skipped
    return lay


def import_many(paths: list[str], work: Path, crs: str | None = None, progress=None):
    """นำเข้าหลายไฟล์พร้อมกัน — ภาพถ่ายมือถือหลายภาพรวมเป็นชั้นเดียว"""
    layers, errors, need_crs = [], [], []
    photos = []
    files = normalize_paths(paths)
    n = max(len(files), 1)
    for i, p in enumerate(files):
        if p.suffix.lower() in PHOTO_EXT and not _has_worldfile(p):
            photos.append(p)
            continue
        try:
            if progress:
                progress(i / n, f"เปิดไฟล์ {p.name}")
            sub = (lambda f, m, i=i, n=n, nm=p.name: progress((i + f) / n, f"{nm}: {m}")) if progress else None
            layers += import_file(p, work, crs, sub)
        except NeedCRS:
            need_crs.append(str(p))
        except ImportError_ as e:
            errors.append({"file": p.name, "message": str(e)})
        except Exception as e:  # noqa: BLE001
            errors.append({"file": p.name, "message": f"เปิดไฟล์ไม่ได้: {e}"})
    if photos:
        if progress:
            progress(0.9, f"อ่านพิกัด GPS จากภาพถ่าย {len(photos)} ภาพ")
        try:
            layers.append(import_photos(photos, work))
        except ImportError_ as e:
            errors.append({"file": f"ภาพถ่าย {len(photos)} ไฟล์", "message": str(e)})
    return layers, errors, need_crs


def _vsi(path: Path) -> list[str]:
    ext = path.suffix.lower()
    if ext == ".kmz":
        with zipfile.ZipFile(path) as z:
            kmls = [n for n in z.namelist() if n.lower().endswith(".kml")]
        if not kmls:
            raise ImportError_("ไฟล์ KMZ นี้ไม่มี KML อยู่ข้างใน")
        return [f"/vsizip/{path.as_posix()}/{k}" for k in kmls]
    if ext == ".zip":
        with zipfile.ZipFile(path) as z:
            inner = [n for n in z.namelist() if Path(n).suffix.lower() in {".shp", ".geojson", ".kml", ".gpkg"}]
        if not inner:
            raise ImportError_("ในไฟล์ ZIP ไม่พบ Shapefile/GeoJSON/KML")
        return [f"/vsizip/{path.as_posix()}/{k}" for k in inner]
    return [str(path)]


def _mojibake(values) -> bool:
    for v in values:
        if isinstance(v, str) and re.search(r"[ -ÿ]{2,}", v):
            return True
    return False


def import_vector(path: Path) -> list[dict]:
    import pyogrio

    layers = []
    for src in _vsi(path):
        try:
            lyr_names = [l[0] for l in pyogrio.list_layers(src)]
        except Exception as e:  # noqa: BLE001
            raise ImportError_(f"เปิดไฟล์ {path.name} ไม่ได้: {e}")
        if path.suffix.lower() == ".gpx":  # GPX: ข้ามชั้นจุดย่อยของเส้นทาง
            lyr_names = [n for n in lyr_names if n in ("waypoints", "routes", "tracks")]
        for ln in lyr_names:
            try:
                layers.append(_read_layer(path, src, ln, len(lyr_names) > 1))
            except Exception:  # noqa: BLE001  ชั้นว่าง
                continue
    layers = [l for l in layers if l is not None]
    if not layers:
        raise ImportError_(f"ไฟล์ {path.name} ไม่มีข้อมูลรูปทรง")
    return layers


def _read_layer(path: Path, src: str, layer: str, multi: bool) -> dict | None:
    import pyogrio.raw as raw

    meta, _, geom, fields = raw.read(src, layer=layer)
    no_cpg = path.suffix.lower() == ".shp" and not path.with_suffix(".cpg").exists()
    if no_cpg and any(_mojibake(f[:200]) for f in fields if f.dtype == object):
        # Shapefile ไทยรุ่นเก่ามักเป็น TIS-620
        meta, _, geom, fields = raw.read(src, layer=layer, encoding="cp874")
    if geom is None or len(geom) == 0:
        return None
    geoms = shapely.from_wkb(geom)
    crs = meta.get("crs") or "EPSG:4326"
    if str(crs).upper() not in ("EPSG:4326", "OGC:CRS84"):
        tr = transformer(crs, 4326)
        geoms = shapely.transform(geoms, lambda xy: np.column_stack(tr.transform(xy[:, 0], xy[:, 1])))
    # ตัดมิติ Z ออก
    geoms = shapely.force_2d(geoms)
    names = list(meta["fields"])
    feats = []
    for i, g in enumerate(geoms):
        if g is None or g.is_empty:
            continue
        props = {}
        for n, col in zip(names, fields):
            v = col[i]
            if isinstance(v, (np.floating, float)) and not np.isfinite(v):
                v = None
            elif isinstance(v, np.generic):
                v = v.item()
            elif v is not None and not isinstance(v, (str, int, float, bool)):
                v = str(v)
            props[n] = v
        feats.append({"type": "Feature", "geometry": shapely.geometry.mapping(g), "properties": props})
    if not feats:
        return None
    b = shapely.total_bounds(np.array([g for g in geoms if g is not None]))
    label = next((n for n in names if LABEL_HINTS.search(n)), names[0] if names else None)
    gtype = str(meta.get("geometry_type", ""))
    return {
        "id": uuid.uuid4().hex[:10],
        "type": "vector",
        "name": f"{path.name}" + (f" : {layer}" if multi else ""),
        "fields": names,
        "label_field": label,
        "geometry_type": gtype,
        "bounds": [[float(b[1]), float(b[0])], [float(b[3]), float(b[2])]],
        "geojson": {"type": "FeatureCollection", "features": feats},
        "count": len(feats),
    }
