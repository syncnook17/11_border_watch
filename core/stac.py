"""ค้นหาและดึงภาพ Sentinel-2 / Landsat 8-9 เฉพาะพื้นที่ที่สนใจ แล้วทำภาพรวมไร้เมฆ (median composite)

แหล่งข้อมูลหลัก: Microsoft Planetary Computer (ฟรี ไม่ต้องสมัคร)
แหล่งสำรอง:    Element84 Earth Search (เฉพาะ Sentinel-2)
"""
from __future__ import annotations

import calendar
import math
import os
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Callable

import numpy as np
from scipy import ndimage
import rasterio
from rasterio.enums import Resampling
from rasterio.transform import from_origin
from rasterio.vrt import WarpedVRT
from shapely.geometry import mapping, shape
from shapely.ops import transform as shp_transform

from .coords import transformer, utm_epsg

PC_URL = "https://planetarycomputer.microsoft.com/api/stac/v1"
ES_URL = "https://earth-search.aws.element84.com/v1"

RES = 10.0  # ความละเอียดกริดวิเคราะห์ (เมตร)
BANDS = ("B", "G", "R", "N", "S1")

# ตั้งค่า GDAL ให้อ่าน COG ผ่านเน็ตช้าได้ดี
GDAL_ENV = dict(
    GDAL_DISABLE_READDIR_ON_OPEN="EMPTY_DIR",
    CPL_VSIL_CURL_ALLOWED_EXTENSIONS=".tif,.TIF,.tiff",
    GDAL_HTTP_MULTIRANGE="YES",
    GDAL_HTTP_MERGE_CONSECUTIVE_RANGES="YES",
    GDAL_HTTP_MAX_RETRY="5",
    GDAL_HTTP_RETRY_DELAY="2",
    GDAL_HTTP_TIMEOUT="60",
    VSI_CACHE="TRUE",
    GDAL_CACHEMAX=512 * 1024 * 1024,  # หน่วยเป็นไบต์ (rasterio ส่งตัวเลขเข้า GDALSetCacheMax64 ตรงๆ)
)

# ชื่อ asset ของแต่ละแหล่ง/เซนเซอร์
ASSETS = {
    ("pc", "S2"): {"B": "B02", "G": "B03", "R": "B04", "N": "B08", "S1": "B11", "mask": "SCL"},
    ("es", "S2"): {"B": "blue", "G": "green", "R": "red", "N": "nir", "S1": "swir16", "mask": "scl"},
    ("pc", "LS"): {"B": "blue", "G": "green", "R": "red", "N": "nir08", "S1": "swir16", "mask": "qa_pixel"},
}
COLLECTIONS = {
    ("pc", "S2"): "sentinel-2-l2a",
    ("es", "S2"): "sentinel-2-c1-l2a",
    ("pc", "LS"): "landsat-c2-l2",
}
SENSOR_NAME = {"S2": "Sentinel-2", "LS": "Landsat 8/9"}


class Cancelled(Exception):
    pass


@dataclass
class Grid:
    crs: str
    transform: object
    width: int
    height: int
    bounds: tuple  # (minx, miny, maxx, maxy) ใน UTM

    @property
    def shape(self):
        return (self.height, self.width)


@dataclass
class Scene:
    """ภาพ 1 วัน (อาจมีหลาย tile) ของเซนเซอร์หนึ่ง"""
    key: str
    sensor: str
    source: str
    date: str
    cloud: float
    items: list = field(default_factory=list)
    preview: str | None = None

    def to_dict(self):
        return {
            "key": self.key,
            "sensor": SENSOR_NAME[self.sensor],
            "date": self.date,
            "cloud": round(self.cloud, 1),
            "preview": self.preview,
            "tiles": len(self.items),
        }


@dataclass
class Composite:
    bands: dict  # ชื่อ -> float32 (H,W) ค่าสะท้อนแสง 0..1 (NaN = ไม่มีข้อมูล)
    valid: np.ndarray
    grid: Grid
    scenes: list  # list[dict]
    sensors: set

    @property
    def coverage(self) -> float:
        return float(self.valid.mean()) if self.valid.size else 0.0


# ----------------------------------------------------------------------------
# กริดของพื้นที่
# ----------------------------------------------------------------------------

def make_grid(aoi_geojson: dict) -> tuple[Grid, object]:
    geom = shape(aoi_geojson)
    c = geom.centroid
    epsg = utm_epsg(c.x, c.y)
    tr = transformer(4326, epsg)
    g_utm = shp_transform(tr.transform, geom)
    minx, miny, maxx, maxy = g_utm.bounds
    minx = math.floor(minx / RES) * RES
    miny = math.floor(miny / RES) * RES
    maxx = math.ceil(maxx / RES) * RES
    maxy = math.ceil(maxy / RES) * RES
    w = int(round((maxx - minx) / RES))
    h = int(round((maxy - miny) / RES))
    grid = Grid(f"EPSG:{epsg}", from_origin(minx, maxy, RES, RES), w, h, (minx, miny, maxx, maxy))
    return grid, g_utm


def aoi_size_km(aoi_geojson: dict) -> tuple[float, float, float]:
    """คืน (กว้าง กม., สูง กม., พื้นที่ ตร.กม.)"""
    _, g_utm = make_grid(aoi_geojson)
    minx, miny, maxx, maxy = g_utm.bounds
    return (maxx - minx) / 1000, (maxy - miny) / 1000, g_utm.area / 1e6


def month_range(y1: int, m1: int, y2: int, m2: int) -> str:
    last = calendar.monthrange(y2, m2)[1]
    return f"{y1:04d}-{m1:02d}-01/{y2:04d}-{m2:02d}-{last:02d}"


# ----------------------------------------------------------------------------
# ค้นหาภาพ
# ----------------------------------------------------------------------------

def _client(source: str):
    import pystac_client

    if source == "pc":
        import planetary_computer

        return pystac_client.Client.open(PC_URL, modifier=planetary_computer.sign_inplace)
    return pystac_client.Client.open(ES_URL)


def _search(source: str, sensor: str, aoi_geojson: dict, dt: str, max_cloud: float) -> list[Scene]:
    client = _client(source)
    query = {"eo:cloud_cover": {"lt": max_cloud}}
    if sensor == "LS":
        query["platform"] = {"in": ["landsat-8", "landsat-9"]}
    search = client.search(
        collections=[COLLECTIONS[(source, sensor)]],
        intersects=aoi_geojson,
        datetime=dt,
        query=query,
        max_items=300,
    )
    groups: dict[str, list] = defaultdict(list)
    for it in search.items():
        d = it.datetime.strftime("%Y-%m-%d") if it.datetime else str(it.properties.get("datetime", ""))[:10]
        groups[d].append(it)
    scenes = []
    for d, items in groups.items():
        cloud = float(np.mean([it.properties.get("eo:cloud_cover", 100) for it in items]))
        prev = None
        for k in ("rendered_preview", "thumbnail"):
            if k in items[0].assets:
                prev = items[0].assets[k].href
                break
        scenes.append(Scene(f"{sensor}:{d}", sensor, source, d, cloud, items, prev))
    scenes.sort(key=lambda s: s.cloud)
    return scenes


def search_scenes(aoi_geojson: dict, dt: str, sensor_mode: str, max_cloud: float = 80) -> list[Scene]:
    """sensor_mode: auto | S2 | LS"""
    scenes: list[Scene] = []
    errors = []
    if sensor_mode in ("auto", "S2"):
        for src in ("pc", "es"):
            try:
                scenes += _search(src, "S2", aoi_geojson, dt, max_cloud)
                break
            except Exception as e:  # noqa: BLE001
                errors.append(f"{src}: {e}")
    if sensor_mode in ("auto", "LS"):
        try:
            scenes += _search("pc", "LS", aoi_geojson, dt, max_cloud)
        except Exception as e:  # noqa: BLE001
            errors.append(f"landsat: {e}")
    if not scenes and errors:
        print("[stac] search failed:\n" + "\n".join(errors))
        raise RuntimeError(network_hint("\n".join(errors)) + "\n\nรายละเอียด:\n" + "\n".join(errors))
    return scenes


def network_hint(err: str) -> str:
    """แปลข้อผิดพลาดของเครือข่ายเป็นคำแนะนำภาษาไทย"""
    e = err.lower()
    hosts = "planetarycomputer.microsoft.com และ earth-search.aws.element84.com"
    if "certificate" in e or "ssl" in e:
        return ("เชื่อมต่อแหล่งภาพดาวเทียมไม่ได้: ใบรับรองความปลอดภัย (SSL) ไม่ผ่าน\n"
                "สาเหตุที่พบบ่อย: นาฬิกาเครื่องไม่ตรง หรือเครือข่ายหน่วยงานตรวจ SSL "
                "→ ตั้งวันเวลาให้ถูกต้อง หรือให้ผู้ดูแลระบบติดตั้งใบรับรองของหน่วยลงใน Windows")
    if "proxy" in e or "407" in e:
        return "เชื่อมต่อแหล่งภาพดาวเทียมไม่ได้: ติดที่ proxy ของเครือข่าย → ขอให้ผู้ดูแลระบบอนุญาต " + hosts
    if "getaddrinfo" in e or "name resolution" in e or "nameresolution" in e or "resolve" in e:
        return "เชื่อมต่อแหล่งภาพดาวเทียมไม่ได้: เครื่องนี้ยังไม่ได้ต่ออินเทอร์เน็ต หรือหาชื่อเว็บไม่เจอ (DNS)"
    if "timed out" in e or "timeout" in e or "connection" in e or "10060" in e or "10061" in e:
        return "เชื่อมต่อแหล่งภาพดาวเทียมไม่ได้: เครือข่ายช้าหรือถูกไฟร์วอลล์บล็อก → ขอให้ผู้ดูแลระบบอนุญาต " + hosts
    return "เชื่อมต่อแหล่งภาพดาวเทียมไม่ได้ กรุณาตรวจสอบอินเทอร์เน็ต"


# ----------------------------------------------------------------------------
# อ่านข้อมูลเฉพาะพื้นที่
# ----------------------------------------------------------------------------

def _scale_offset(item, asset_key: str, source: str, sensor: str) -> tuple[float, float]:
    if sensor == "LS":
        return 2.75e-5, -0.2
    a = item.assets[asset_key]
    rb = a.extra_fields.get("raster:bands")
    if source == "es" and rb:
        return float(rb[0].get("scale", 1e-4)), float(rb[0].get("offset", 0.0))
    # Planetary Computer: ตั้งแต่ processing baseline 04.00 มี offset -1000
    try:
        pb = float(item.properties.get("s2:processing_baseline", "0"))
    except ValueError:
        pb = 0.0
    return 1e-4, (-0.1 if pb >= 4.0 else 0.0)


def _read_warp(href: str, grid: Grid, resampling: Resampling) -> np.ndarray:
    with rasterio.Env(**GDAL_ENV):
        with rasterio.open(href) as src:
            with WarpedVRT(
                src,
                crs=grid.crs,
                transform=grid.transform,
                width=grid.width,
                height=grid.height,
                resampling=resampling,
                src_nodata=src.nodata if src.nodata is not None else 0,
                nodata=0,
            ) as vrt:
                return vrt.read(1)


def _mask_valid(sensor: str, m: np.ndarray) -> np.ndarray:
    if sensor == "S2":
        # SCL: 0 nodata, 1 saturated, 3 cloud shadow, 8/9 cloud, 10 cirrus, 11 snow
        return ~np.isin(m, (0, 1, 3, 8, 9, 10, 11))
    m = m.astype(np.uint16)
    bad = (1 << 0) | (1 << 1) | (1 << 2) | (1 << 3) | (1 << 4)
    return (m != 0) & ((m & bad) == 0)


def read_scene(scene: Scene, grid: Grid, pool: ThreadPoolExecutor, min_valid: float = 0.05):
    """อ่าน 1 วัน → (dict แบนด์, valid mask) หรือ None ถ้าเมฆบังเกือบหมด"""
    keys = ASSETS[(scene.source, scene.sensor)]
    # 1) อ่านหน้ากากเมฆก่อน (ไฟล์เล็ก) เพื่อประหยัดเน็ต
    valid = np.zeros(grid.shape, bool)
    for it in scene.items:
        if keys["mask"] not in it.assets:
            continue
        m = _read_warp(it.assets[keys["mask"]].href, grid, Resampling.nearest)
        valid |= _mask_valid(scene.sensor, m)
    if valid.mean() < min_valid:
        return None

    # 2) อ่านแบนด์สี (หลาย tile ในวันเดียวกัน → เติมกัน)
    out = {b: np.full(grid.shape, np.nan, np.float32) for b in BANDS}
    jobs = []
    for it in scene.items:
        for b in BANDS:
            if keys[b] in it.assets:
                jobs.append((it, b, pool.submit(_read_warp, it.assets[keys[b]].href, grid, Resampling.bilinear)))
    for it, b, fut in jobs:
        dn = fut.result()
        sc, off = _scale_offset(it, keys[b], scene.source, scene.sensor)
        refl = dn.astype(np.float32) * sc + off
        fill = (dn > 0) & np.isnan(out[b])
        out[b][fill] = refl[fill]
    for b in BANDS:
        valid &= ~np.isnan(out[b])
    return out, valid


def build_composite(
    scenes: list[Scene],
    grid: Grid,
    progress: Callable[[float, str], None] | None = None,
    cancel: Callable[[], bool] | None = None,
    max_dates: int = 8,
    target_obs: int = 3,
    fixed: bool = False,
) -> Composite:
    """อ่านภาพเรียงตามเมฆน้อยสุด แล้วรวมแบบถ่วงน้ำหนัก (ดู _blend)

    fixed=True: ผู้ใช้เลือกภาพเอง → ใช้ทุกภาพที่เลือก ไม่หยุดก่อน
    """
    progress = progress or (lambda f, m: None)
    stacks = {b: [] for b in BANDS}
    valids = []
    used = []
    sensors = set()
    limit = len(scenes) if fixed else min(len(scenes), max_dates + 4)
    with ThreadPoolExecutor(max_workers=6) as pool:
        for i, sc in enumerate(scenes[:limit]):
            if cancel and cancel():
                raise Cancelled()
            progress(i / max(limit, 1), f"กำลังดาวน์โหลดภาพ {SENSOR_NAME[sc.sensor]} วันที่ {sc.date} (เมฆ {sc.cloud:.0f}%)")
            try:
                res = read_scene(sc, grid, pool)
            except Exception as e:  # noqa: BLE001  เน็ตหลุดบางภาพ → ข้ามไป
                progress(i / max(limit, 1), f"ข้ามภาพ {sc.date}: {e}")
                continue
            if res is None:
                continue
            bands, valid = res
            # ตัดขอบเมฆ/เงาเมฆออกอีก ~20 ม. (หน้ากาก SCL 20 ม. มักเหลือหมอกบางๆ ตามขอบ)
            valid = valid & ~ndimage.binary_dilation(~valid, iterations=2)
            for b in BANDS:
                arr = bands[b]
                arr[~valid] = np.nan
                stacks[b].append(arr)
            valids.append(valid)
            used.append(sc.to_dict() | {"valid": round(float(valid.mean()) * 100, 1)})
            sensors.add(sc.sensor)
            if not fixed:
                nobs = np.sum(valids, axis=0)
                if len(valids) >= max_dates:
                    break
                if len(valids) >= target_obs and (nobs >= min(target_obs, 2)).mean() > 0.99:
                    break
    if not valids:
        raise RuntimeError("ไม่พบภาพที่ไม่มีเมฆในช่วงเวลานี้ ลองขยายช่วงเดือนให้กว้างขึ้น")
    progress(1.0, "กำลังรวมภาพให้ไร้เมฆ")
    comp = _blend(stacks, valids)
    valid = ~np.isnan(comp["R"])
    for b in BANDS:
        valid &= ~np.isnan(comp[b])
    return Composite(comp, valid, grid, used, sensors)


def _blend(stacks: dict, valids: list) -> dict:
    """รวมหลายวันเป็นภาพเดียวแบบถ่วงน้ำหนัก (แทน median)

    - น้ำหนักลดลงใกล้ขอบเมฆ (ไล่ระดับ ~40 ม.) → รอยต่อระหว่างวันไม่เป็นเหลี่ยม/ริ้ว
    - น้ำหนักลดลงเมื่อแบนด์น้ำเงินสูงกว่าค่าอ้างอิง (หมอก/เมฆบางเหลืออยู่)
      ค่าอ้างอิง = เปอร์เซ็นไทล์ที่ 30 ของน้ำเงิน (ไม่ใช่ค่าต่ำสุด เพื่อไม่เลือกเงาเมฆ)
    """
    import warnings

    n = len(valids)
    blue = np.stack(stacks["B"])
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        ref = np.nanpercentile(blue, 30, axis=0) if n >= 3 else np.nanmin(blue, axis=0)
    w = np.zeros(blue.shape, np.float32)
    for i, v in enumerate(valids):
        edge = np.clip(ndimage.distance_transform_edt(v) / 4.0, 0.05, 1.0)
        haze = np.exp(-np.abs(np.nan_to_num(blue[i] - ref, nan=1.0)) / 0.015)
        w[i] = np.where(v, edge * haze, 0).astype(np.float32)
    wsum = w.sum(0)
    out = {}
    for b in BANDS:
        x = np.nan_to_num(np.stack(stacks[b]))
        with np.errstate(invalid="ignore", divide="ignore"):
            out[b] = np.where(wsum > 0, (w * x).sum(0) / wsum, np.nan).astype(np.float32)
    return out


def fill_gaps(base: Composite, extra: Composite) -> Composite:
    """เติมช่องว่าง (เมฆ) ของ base ด้วยข้อมูลจาก extra (เช่น Landsat)"""
    holes = ~base.valid & extra.valid
    if not holes.any():
        return base
    for b in BANDS:
        base.bands[b][holes] = extra.bands[b][holes]
    base.valid = base.valid | holes
    base.scenes += extra.scenes
    base.sensors |= extra.sensors
    return base


def aoi_mask(grid: Grid, g_utm) -> np.ndarray:
    from rasterio.features import geometry_mask

    return geometry_mask([mapping(g_utm)], out_shape=grid.shape, transform=grid.transform, invert=True)


os.environ.setdefault("GDAL_HTTP_USERAGENT", "BorderWatch/1.0")
