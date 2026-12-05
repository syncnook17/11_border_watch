"""Backend ของ S.BorderWatch (FastAPI) ให้บริการเฉพาะเครื่องตัวเอง (127.0.0.1)

โหมดงาน:
  pair        เปรียบเทียบ 2 ห้วงเวลา — แต่ละห้วงเป็น "ดาวเทียม" หรือ "โดรน" ก็ได้
  timeseries  ดาวเทียมย้อนหลังหลายปี (พื้นที่น้ำ/ดิน/เกาะ รายปี)
"""
from __future__ import annotations

import datetime as dt
import io
import json
import os
import sys
import threading
import time
import traceback
import uuid
from dataclasses import dataclass, field
from pathlib import Path

import anyio
import numpy as np
from fastapi import FastAPI, File, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from shapely.geometry import mapping, shape

from core import change, convert, coords, detect, drone, export, gis_import, kmz, mgrs_grid, render, shoreline, sr, stac, zones
from core.paths import WEB_DIR, WORK_DIR

# โหลด rio_tiler ล่วงหน้าครั้งเดียว: ถ้าปล่อยให้ import ครั้งแรกตอนขอ tile หลายภาพพร้อมกัน
# เธรดจะชนกันเป็น _DeadlockError แล้ว tile ช่องนั้นหายไป (เกิดหลังเริ่มเซิร์ฟเวอร์ใหม่)
import rio_tiler.errors  # noqa: E402,F401
import rio_tiler.io  # noqa: E402,F401

APP_VERSION = "2.0.1"
MAX_KM = 15.5        # ดาวเทียม: ยอมเกินเล็กน้อยจาก 15 กม.

app = FastAPI(title="S.BorderWatch")

LAYERS: dict[str, dict] = {}    # id -> {path, render}  (ภาพที่เสิร์ฟเป็น tile)
VLAYERS: dict[str, dict] = {}   # id -> ชั้นเวกเตอร์ที่นำเข้า (ใช้ตอนทำ KMZ / แนวกันชน)
DRONES: dict[str, dict] = {}    # id -> ข้อมูลไฟล์โดรน/DSM
SCENE_CACHE: dict[str, stac.Scene] = {}
TASKS: dict[str, dict] = {}     # id -> ความคืบหน้าของงานสั้น (เปิดไฟล์/แปลงไฟล์/ส่งออก) ให้หน้าจอดึงไปแสดง


def _task(tid: str | None, a: float = 0.0, b: float = 1.0):
    """ฟังก์ชัน progress(frac, msg) ที่บันทึกความคืบหน้าของงาน tid (ช่วง a..b)"""
    if not tid:
        return lambda frac, msg=None: None
    if tid not in TASKS:
        while len(TASKS) > 50:
            TASKS.pop(next(iter(TASKS)))
        TASKS[tid] = {"frac": 0.0, "msg": "", "t0": time.time()}
    t = TASKS[tid]

    def f(frac, msg=None):
        t["frac"] = max(t["frac"], a + (b - a) * min(max(float(frac), 0.0), 1.0))
        if msg:
            t["msg"] = msg
    return f


@app.get("/api/task/{tid}")
def task_status(tid: str):
    t = TASKS.get(tid)
    if not t:
        return {"frac": 0.0, "msg": "", "elapsed": 0}
    return {"frac": round(t["frac"], 4), "msg": t["msg"], "elapsed": int(time.time() - t["t0"])}


# ----------------------------------------------------------------------------
# งานประมวลผล
# ----------------------------------------------------------------------------

@dataclass
class Job:
    id: str
    req: dict
    state: str = "running"   # running | done | error | cancelled
    progress: float = 0.0
    step: str = ""
    log: list = field(default_factory=list)
    error: str | None = None
    cancel: bool = False
    files: dict = field(default_factory=dict)
    result: dict | None = None
    started: float = field(default_factory=time.time)


JOB: Job | None = None
_job_lock = threading.Lock()


class Source(BaseModel):
    kind: str = "sat"                 # sat | drone
    y1: int | None = None
    m1: int | None = None
    y2: int | None = None
    m2: int | None = None
    picks: list[str] | None = None
    drone_id: str | None = None
    dsm_id: str | None = None
    date: str | None = None           # วันที่บินโดรน (YYYY-MM-DD)


class TS(BaseModel):
    y1: int
    y2: int
    m1: int
    m2: int


class ProcessReq(BaseModel):
    mode: str = "pair"
    aoi: dict
    old: Source | None = None
    new: Source | None = None
    ts: TS | None = None
    sensor: str = "auto"
    sensitivity: float = 1.0
    min_area_rai: float = 0.5
    drone_min_m2: float = 20.0
    use_ai: bool = True
    detect_buildings: bool = True
    detect_objects: bool = True
    shoreline: bool = True


class Period(BaseModel):
    y1: int
    m1: int
    y2: int
    m2: int
    picks: list[str] | None = None


class ScenesReq(BaseModel):
    aoi: dict
    period: Period
    sensor: str = "auto"


class AoiReq(BaseModel):
    aoi: dict
    drone: bool = False


class ImportReq(BaseModel):
    paths: list[str]
    crs: str | None = None
    task: str | None = None


class ExportReq(BaseModel):
    task: str | None = None
    kind: str            # geotiff | vector | png | pdf | all
    folder: str
    png: str | None = None          # ภาพ LINE ที่หน้าจอวาด (โหมดย้อนหลังหลายปี)
    area_name: str = ""             # ชื่อบริเวณบนหัวแผนที่ LINE (โหมดเทียบ 2 ช่วงเวลา)
    sketch: dict | None = None      # สิ่งที่วาดบนแผนที่ (GeoJSON) แสดงบนแผนที่ LINE
    pages: list[str] | None = None


class KmzReq(BaseModel):
    task: str | None = None
    sketch: dict | None = None
    mode: str = "mobile"                    # mobile = แอป Google Earth มือถือ | pro = Google Earth Pro (ซูมลึก)
    folder: str
    budget_mb: float | None = 20
    images: list[str] = ["old", "new"]      # old | new | <id ภาพที่นำเข้า>
    changes: bool = True
    objects: bool = True
    shoreline: bool = True
    grid: bool = True
    vector_ids: list[str] = []
    pins: dict | None = None
    title: str | None = None


class ConvVector(BaseModel):
    id: str
    color: str = "#00e5ff"
    label_field: str | None = None


class ConvertReq(BaseModel):
    task: str | None = None
    sketch: dict | None = None              # สิ่งที่วาดบนแผนที่ (GeoJSON FeatureCollection)
    mode: str = "mobile"                    # mobile | pro
    folder: str
    title: str = ""
    budget_mb: float | None = 20
    raster_ids: list[str] = []
    vectors: list[ConvVector] = []
    grid: bool = True
    mgrs_in_name: bool = True
    fmt: str = "kmz"                        # kmz | kml (kml ได้เฉพาะไม่มีภาพ)


class SketchKmzReq(BaseModel):
    folder: str
    title: str = ""
    sketch: dict
    grid: bool = True
    mgrs_in_name: bool = True
    task: str | None = None


class GeoJsonSaveReq(BaseModel):
    folder: str
    name: str = ""
    geojson: dict


class PathReq(BaseModel):
    path: str


class ZoneReq(BaseModel):
    zone: dict | None = None
    layer_id: str | None = None
    buffer_m: float = 500


def _geom(aoi: dict) -> dict:
    if aoi.get("type") == "Feature":
        return aoi["geometry"]
    if aoi.get("type") == "FeatureCollection":
        return aoi["features"][0]["geometry"]
    return aoi


def _check_aoi(aoi: dict, is_drone: bool = False) -> dict:
    w, h, a = stac.aoi_size_km(_geom(aoi))
    too_small = a * 1e6 < 100  # < 100 ตร.ม. (เช่น กดวาดสี่เหลี่ยมแล้วคลิกโดยไม่ได้ลาก)
    ok = not too_small and (is_drone or (w <= MAX_KM and h <= MAX_KM))
    msg = ("พื้นที่เล็กเกินไป กรุณากดค้างแล้วลากบนแผนที่เพื่อวาดสี่เหลี่ยม" if too_small else
           "" if ok else f"พื้นที่ใหญ่เกินไป ({w:.1f} × {h:.1f} กม.) กรุณาวาดไม่เกิน 15 × 15 กม.")
    return {"width_km": round(w, 2), "height_km": round(h, 2), "area_km2": round(a, 3),
            "area_rai": round(a * 625, 0), "ok": ok, "message": msg}


# ----------------------------------------------------------------------------
# Routes: ทั่วไป
# ----------------------------------------------------------------------------

INSTANCE = uuid.uuid4().hex[:8]          # เปลี่ยนทุกครั้งที่ server เริ่มใหม่
_LOADED_AT = time.time()
_SRC_DIR = Path(__file__).resolve().parent.parent


@app.get("/api/ping")
def ping():
    """หน้าจอใช้ตรวจว่า server ถูกรีสตาร์ต (ข้อมูลที่เปิดไว้หาย) หรือกำลังรันโค้ดเก่า (โหมดนักพัฒนา)"""
    stale = False
    if not getattr(sys, "frozen", False):
        try:
            newest = max(p.stat().st_mtime for d in ("core", "server") for p in (_SRC_DIR / d).glob("*.py"))
            stale = newest > _LOADED_AT + 1
        except ValueError:
            pass
    return {"instance": INSTANCE, "stale": stale}


@app.get("/api/info")
def info():
    return {
        "version": APP_VERSION,
        "device": sr.device_name(),
        "model": sr.model_path().exists(),
        "geoai": detect.models_available(),
        "classes": change.CLASSES,
        "crs_choices": gis_import.CRS_CHOICES,
        "today": dt.date.today().isoformat(),
    }


@app.post("/api/aoi/check")
def aoi_check(req: AoiReq):
    return _check_aoi(req.aoi, req.drone)


@app.get("/api/parse_coord")
def parse_coord(q: str):
    try:
        lon, lat = coords.parse(q)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return coords.describe(lon, lat)


@app.get("/api/geocode")
def geocode(q: str, mode: str = "search", lat: float | None = None, lon: float | None = None):
    """ค้นหาชื่อสถานที่ (mode: suggest = ระหว่างพิมพ์ | search = กด Enter)"""
    import requests

    from core import geocode as gc

    try:
        return {"results": list(gc.search(q, mode, lat, lon))}
    except requests.RequestException as e:
        raise HTTPException(502, f"ค้นหาสถานที่ไม่ได้ (ต้องใช้อินเทอร์เน็ต): {e}") from e


@app.get("/api/mgrs_grid")
def api_mgrs_grid(w: float, s: float, e: float, n: float, z: float):
    return mgrs_grid.grid(w, s, e, n, zoom=z)


@app.post("/api/scenes")
def scenes(req: ScenesReq):
    p = req.period
    dtr = stac.month_range(p.y1, p.m1, p.y2, p.m2)
    try:
        lst = stac.search_scenes(_geom(req.aoi), dtr, req.sensor)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(502, str(e))
    for s in lst:
        SCENE_CACHE[s.key] = s
    return {"scenes": [s.to_dict() for s in lst]}


# ----------------------------------------------------------------------------
# โดรน
# ----------------------------------------------------------------------------

@app.post("/api/drone/add")
def drone_add(req: ImportReq):
    out, errors = [], []
    prog = _task(req.task)
    for n, p in enumerate(req.paths):
        prog(n / max(len(req.paths), 1), f"อ่านภาพโดรน {Path(p).name} (ภาพใหญ่อาจใช้เวลาหลายนาที)")
        ext = Path(p).suffix.lower()
        if ext in gis_import.UNSUPPORTED:
            errors.append({"file": Path(p).name, "message": "ECW/MrSID เปิดไม่ได้ กรุณาแปลงเป็น GeoTIFF ก่อน"})
            continue
        try:
            i = drone.info(p)
        except Exception as e:  # noqa: BLE001
            print(f"[drone] open failed {p}\n{traceback.format_exc()}")
            errors.append({"file": Path(p).name, "message": f"เปิดไม่ได้: {e}"})
            continue
        i["display"] = drone.display_path(p, WORK_DIR) if i["kind"] == "ortho" else p
        DRONES[i["id"]] = i
        lid = f"drone_{i['id']}"
        if i["kind"] == "ortho":
            LAYERS[lid] = {"path": i["display"], "render": {"indexes": (1, 2, 3)}}
        i["layer"] = lid if i["kind"] == "ortho" else None
        out.append({k: v for k, v in i.items() if k not in ("display",)})
    return {"files": out, "errors": errors}


async def _save_uploads(files: list[UploadFile]) -> list[str]:
    """บันทึกไฟล์ที่ลากมาวาง (drag & drop) ลงโฟลเดอร์งาน แล้วคืน path"""
    d = WORK_DIR / f"upload_{uuid.uuid4().hex[:6]}"
    d.mkdir(parents=True, exist_ok=True)
    paths = []
    for f in files:
        p = d / Path(f.filename).name
        with open(p, "wb") as out:
            while chunk := await f.read(1 << 20):
                out.write(chunk)
        paths.append(str(p))
    return paths


@app.post("/api/drone/upload")
async def drone_upload(files: list[UploadFile] = File(...), task: str | None = None):
    paths = await _save_uploads(files)
    return await anyio.to_thread.run_sync(drone_add, ImportReq(paths=paths, task=task))


# ----------------------------------------------------------------------------
# งานประมวลผล
# ----------------------------------------------------------------------------

@app.post("/api/process")
def process(req: ProcessReq):
    global JOB
    is_drone = req.mode == "pair" and any(s and s.kind == "drone" for s in (req.old, req.new))
    chk = _check_aoi(req.aoi, is_drone)
    if not chk["ok"]:
        raise HTTPException(400, chk["message"])
    if req.mode == "pair":
        for s in (req.old, req.new):
            if s is None:
                raise HTTPException(400, "ข้อมูลห้วงเวลาไม่ครบ")
            if s.kind == "drone" and (not s.drone_id or s.drone_id not in DRONES):
                raise HTTPException(400, "ยังไม่ได้เลือกไฟล์ภาพโดรน")
    with _job_lock:
        if JOB and JOB.state == "running":
            raise HTTPException(409, "กำลังประมวลผลงานก่อนหน้าอยู่")
        JOB = Job(uuid.uuid4().hex[:8], req.model_dump())
        threading.Thread(target=_run_job, args=(JOB,), daemon=True).start()
    return {"id": JOB.id}


@app.post("/api/cancel")
def cancel():
    if JOB and JOB.state == "running":
        JOB.cancel = True
    return {"ok": True}


@app.get("/api/status")
def status():
    if not JOB:
        return {"state": "idle"}
    return {
        "state": JOB.state, "progress": round(JOB.progress, 3), "step": JOB.step,
        "log": JOB.log[-30:], "error": JOB.error, "elapsed": round(time.time() - JOB.started),
    }


@app.get("/api/result")
def result():
    if not JOB or JOB.state != "done":
        raise HTTPException(404, "ยังไม่มีผลลัพธ์")
    return JOB.result


# ----------------------------------------------------------------------------
# Tiles / ไฟล์ภาพ
# ----------------------------------------------------------------------------

@app.get("/tiles/{lid}/{z}/{x}/{y}.png")
def tiles(lid: str, z: int, x: int, y: int):
    no_store = {"Cache-Control": "no-store"}
    lay = LAYERS.get(lid)
    if not lay:  # เช่น เซิร์ฟเวอร์เพิ่งเริ่มใหม่ ชั้นข้อมูลในหน่วยความจำหายไป
        return Response(render.empty_png(), status_code=404, media_type="image/png", headers=no_store)
    try:
        png = render.tile_png(lay["path"], z, x, y, lay.get("render"))
    except Exception as e:  # noqa: BLE001
        # ห้าม cache: ไม่งั้นช่องนี้จะว่างค้างจนกว่า cache หมดอายุ (เห็นเป็นสี่เหลี่ยมโหว่บนแผนที่)
        print(f"[tile] {lid} {z}/{x}/{y}: {type(e).__name__}: {e}", file=sys.stderr)
        return Response(render.empty_png(), status_code=503, media_type="image/png", headers=no_store)
    return Response(png, media_type="image/png", headers={"Cache-Control": "max-age=3600"})


@app.get("/ts/{name}")
def ts_image(name: str):
    p = WORK_DIR / Path(name).name
    if not p.exists() or p.suffix != ".png":
        raise HTTPException(404)
    return FileResponse(p, media_type="image/png")


@app.get("/photo/{name}")
def photo(name: str):
    p = WORK_DIR / "photos" / Path(name).name
    if not p.exists():
        raise HTTPException(404)
    return FileResponse(p, media_type="image/jpeg")


# ----------------------------------------------------------------------------
# นำเข้า GIS
# ----------------------------------------------------------------------------

@app.post("/api/import")
def do_import(req: ImportReq):
    return _import_paths(req.paths, req.crs, req.task)


@app.post("/api/import_upload")
async def import_upload(files: list[UploadFile] = File(...), crs: str | None = None, task: str | None = None):
    """สำหรับลากไฟล์มาวาง (drag & drop) — บันทึกลงโฟลเดอร์งานก่อนแล้วค่อยเปิด"""
    paths = await _save_uploads(files)
    return await anyio.to_thread.run_sync(_import_paths, paths, crs, task)


def _import_paths(paths: list[str], crs: str | None, task: str | None = None):
    layers, errors, need_crs = gis_import.import_many(paths, WORK_DIR, crs, _task(task))
    out = []
    for lay in layers:
        if lay["type"] == "raster":
            LAYERS[lay["id"]] = {"path": lay["path"], "render": lay["render"], "name": lay["name"]}
            lay = {k: v for k, v in lay.items() if k not in ("path", "render")}
        else:
            VLAYERS[lay["id"]] = lay
        out.append(lay)
    return {"layers": out, "errors": errors, "need_crs": need_crs, "crs_choices": gis_import.CRS_CHOICES}


# ----------------------------------------------------------------------------
# แนวกันชน / แจ้งเตือน
# ----------------------------------------------------------------------------

def _result_items(job: Job) -> list[dict]:
    items = []
    for f in job.files.get("feats", []):
        items.append({"ref": f"c{f['id']}", "group": "change", "name": f["name"], "color": f["color"],
                      "geometry": mapping(f["geom"]), "center": f["center"]})
    for f in job.files.get("objects_new", []):
        items.append({"ref": f"o{f['id']}", "group": "object", "name": f["name"], "color": f["color"],
                      "geometry": mapping(f["geom"]), "center": f["center"]})
    return items


@app.post("/api/zones")
def api_zones(req: ZoneReq):
    if not JOB or JOB.state != "done":
        raise HTTPException(400, "ยังไม่มีผลลัพธ์")
    zone = req.zone
    if req.layer_id:
        lay = VLAYERS.get(req.layer_id)
        if not lay:
            raise HTTPException(404, "ไม่พบชั้นข้อมูล")
        zone = lay["geojson"]
    if not zone:
        raise HTTPException(400, "ยังไม่ได้เลือกเส้นเขต")
    isl = None
    sh = (JOB.result or {}).get("shoreline")
    if sh:
        isl = [r.get("geom_new") or r.get("geom_old") for r in sh["islands"]]
    try:
        res = zones.evaluate(_result_items(JOB), zone, req.buffer_m, isl)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(400, f"คำนวณแนวกันชนไม่ได้: {e}")
    JOB.files["zone"] = {"zone": zone, "buffer": res["buffer"], "buffer_m": req.buffer_m}
    return res


# ----------------------------------------------------------------------------
# ส่งออก
# ----------------------------------------------------------------------------

@app.get("/api/report_image/{which}")
def report_image(which: str, max_size: int = 1400, outline: int = 1):
    """ภาพสำหรับรายงาน PDF/PNG: old | new (+ เส้นขอบจุดเปลี่ยน พร้อมหมายเลข)"""
    if not JOB or JOB.state != "done" or JOB.result.get("mode") != "pair":
        raise HTTPException(404)
    key = "rgb_old" if which == "old" else "rgb_new"
    img = _report_png(JOB, key, max_size, bool(outline) and which == "new")
    return Response(img, media_type="image/png")


def _line_map(area_name: str, sketch: dict | None = None) -> bytes:
    from core import linemap

    return linemap.render_line_map(JOB.files["rgb_old"], JOB.files["rgb_new"], JOB.result,
                                   JOB.files.get("feats", []), area_name, sketch)


class LineMapReq(BaseModel):
    area_name: str = ""
    sketch: dict | None = None


@app.post("/api/line_map")
def line_map(req: LineMapReq):
    """ตัวอย่างแผนที่ส่ง LINE: ภาพเดียว ภาพก่อนอยู่บน ภาพหลังอยู่ล่าง (JPEG ความละเอียดสูง)"""
    if not JOB or JOB.state != "done" or JOB.result.get("mode") != "pair":
        raise HTTPException(404, "ไม่มีผลลัพธ์บนเซิร์ฟเวอร์ (ถ้าเซิร์ฟเวอร์เพิ่งเริ่มใหม่ ต้องประมวลผลใหม่)")
    return Response(_line_map(req.area_name, req.sketch), media_type="image/jpeg",
                    headers={"Cache-Control": "no-store"})


@app.get("/api/area_name")
def api_area_name():
    """ชื่อบริเวณจากพิกัดกลางของผลลัพธ์ (OpenStreetMap) ใช้เติมให้ก่อน ผู้ใช้แก้ได้"""
    import requests
    from core import geocode as gc

    if not JOB or not JOB.result:
        raise HTTPException(400, "ยังไม่มีผลลัพธ์")
    c = JOB.result["center"]
    try:
        return {"name": gc.area_name(c["lat"], c["lon"])}
    except requests.RequestException as e:
        raise HTTPException(502, f"หาชื่อบริเวณไม่ได้ (ต้องใช้อินเทอร์เน็ต): {e}") from e


def _out_dir(folder: str) -> tuple[Path, str]:
    f = Path(folder)
    if not f.exists():
        raise HTTPException(400, f"ไม่พบโฟลเดอร์ {f}")
    base = f"BW_{dt.datetime.now():%Y%m%d_%H%M}"
    out = f / base
    out.mkdir(parents=True, exist_ok=True)
    return out, base


@app.post("/api/export")
def do_export(req: ExportReq):
    if not JOB or JOB.state != "done":
        raise HTTPException(400, "ยังไม่มีผลลัพธ์ให้ส่งออก")
    out_dir, base = _out_dir(req.folder)
    written = []
    kinds = {"geotiff", "vector", "png", "pdf"} if req.kind == "all" else {req.kind}
    prog = _task(req.task)
    if "geotiff" in kinds:
        prog(0.1, "บันทึก GeoTIFF")
        written += export.write_rasters(JOB, out_dir, base)
    if "vector" in kinds:
        prog(0.6, "บันทึก Shapefile / KML")
        written += export.write_vectors(JOB.files.get("feats", []), out_dir, base)
        objs = JOB.files.get("objects_new", [])
        if objs:
            written += export.write_vectors(objs, out_dir, base, "objects")
    if "png" in kinds and JOB.result.get("mode") == "pair":
        prog(0.5, "สร้างแผนที่ส่ง LINE")
        path = out_dir / f"{base}_LINE.jpg"
        path.write_bytes(_line_map(req.area_name, req.sketch))
        written.append(path)
    elif "png" in kinds and req.png:
        written.append(export.write_png(req.png, out_dir / f"{base}_LINE.png"))
    if "pdf" in kinds and req.pages:
        prog(0.85, "สร้างรายงาน PDF")
        written.append(export.write_pdf(req.pages, out_dir / f"{base}_report.pdf"))
    return {"folder": str(out_dir), "files": [p.name for p in written]}


@app.post("/api/export_kmz")
def do_export_kmz(req: KmzReq):
    if not JOB or JOB.state != "done":
        raise HTTPException(400, "ยังไม่มีผลลัพธ์ให้ส่งออก")
    out_dir, base = _out_dir(req.folder)
    R = JOB.result
    rasters, folders, files = [], [], {}
    labels = {"old": f"ภาพเก่า {R.get('old', {}).get('label', '')}", "new": f"ภาพใหม่ {R.get('new', {}).get('label', '')}"}
    for im in req.images:
        if im in ("old", "new") and JOB.files.get(f"rgb_{im}"):
            rasters.append({"name": labels[im], "path": JOB.files[f"rgb_{im}"]})
        elif im in LAYERS:
            rasters.append({"name": LAYERS[im].get("name", im), "path": LAYERS[im]["path"]})
    if req.changes and JOB.files.get("feats"):
        folders.append(kmz.folder("จุดเปลี่ยนแปลง", [
            kmz.placemark(f"#{f['id']} {f['name']}", f["geom"], f["color"],
                          _desc(f, area=f"{f['area_rai']:.2f} ไร่")) for f in JOB.files["feats"]]))
    if req.objects:
        for when, label in (("new", "ใหม่"), ("old", "เก่า")):
            objs = JOB.files.get(f"objects_{when}", [])
            if objs:
                folders.append(kmz.folder(f"วัตถุที่ AI ตรวจพบ (ภาพ{label})", [
                    kmz.placemark(f["name"], f["geom"], f["color"], _desc(f, area=f"{f['area_m2']:.0f} ตร.ม."),
                                  fill_alpha=90) for f in objs], visible=when == "new"))
    sh = R.get("shoreline")
    if req.shoreline and sh:
        items = []
        for key, name, color in (("shore_old", "แนวตลิ่ง (เก่า)", "#ffd60a"), ("shore_new", "แนวตลิ่ง (ใหม่)", "#00e5ff")):
            if sh.get(key):
                items.append(kmz.placemark(name, shape(sh[key]), color, width=3))
        for r in sh["islands"]:
            g = r.get("geom_new") or r.get("geom_old")
            if g:
                items.append(kmz.placemark(f"{r['name']} ({r['status']})", shape(g), "#c49a6c",
                                           f"เดิม {r['area_old_rai']} ไร่ → ปัจจุบัน {r['area_new_rai']} ไร่<br>MGRS {r['center']['mgrs']}"))
        folders.append(kmz.folder("ตลิ่ง / เกาะดอน", items))
    z = JOB.files.get("zone")
    if z:
        folders.append(kmz.folder(f"แนวกันชน {z['buffer_m']:.0f} ม.", [
            kmz.placemark("แนวกันชน", shape(z["buffer"]), "#ff0000", fill_alpha=30)]))
    if req.pins and req.pins.get("features"):
        folders.append(kmz.folder("หมุด", [
            kmz.placemark(f["properties"].get("name", "หมุด"), shape(f["geometry"]), "#ff3b30",
                          f"MGRS {coords.describe(*f['geometry']['coordinates'][:2])['mgrs']}") for f in req.pins["features"]]))
    if req.sketch and req.sketch.get("features"):
        folders.append(convert.sketch_folder(req.sketch)[0])
    for vid in req.vector_ids:
        lay = VLAYERS.get(vid)
        if not lay:
            continue
        items = []
        for f in lay["geojson"]["features"]:
            props = f.get("properties") or {}
            name = str(props.get(lay.get("label_field") or "", "") or "")
            desc = "<br>".join(f"<b>{k}</b>: {v}" for k, v in props.items() if not str(k).startswith("_") and k != "photo")
            if props.get("_photo_id"):
                ph = WORK_DIR / "photos" / f"{props['_photo_id']}.jpg"
                if ph.exists():
                    files[f"files/{ph.name}"] = ph.read_bytes()
                    desc = f'<img src="files/{ph.name}" width="360"><br>' + desc
            items.append(kmz.placemark(name, shape(f["geometry"]), "#00e5ff", desc))
        folders.append(kmz.folder(lay["name"], items))
    b = R.get("bounds")
    bounds4326 = (b[0][1], b[0][0], b[1][1], b[1][0]) if b else None
    out = out_dir / f"{base}.kmz"
    try:
        res = kmz.build(out, req.title or f"S.BorderWatch {R.get('created', '')}", rasters, folders, files,
                        progress=_task(req.task), mode=req.mode,
                        budget_mb=req.budget_mb, bounds4326=bounds4326, with_grid=req.grid)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(500, f"สร้าง KMZ ไม่สำเร็จ: {e}")
    return {"folder": str(out_dir), "files": [out.name], "size_mb": res["size_mb"], "rasters": res["rasters"]}


@app.post("/api/convert")
def do_convert(req: ConvertReq):
    """เครื่องมือแปลงไฟล์: ภาพ → KMZ SuperOverlay, เวกเตอร์ → KML/KMZ พร้อมพิกัด MGRS (ไม่ต้องมีผลวิเคราะห์)"""
    folder = Path(req.folder)
    if not folder.is_dir():
        raise HTTPException(400, f"ไม่พบโฟลเดอร์ {folder}")
    rasters = [{"name": LAYERS[i].get("name", i), "path": LAYERS[i]["path"], "id": i} for i in req.raster_ids if i in LAYERS]
    vecs = [(VLAYERS[v.id], v) for v in req.vectors if v.id in VLAYERS]
    has_sketch = bool(req.sketch and req.sketch.get("features"))
    if not rasters and not vecs and not has_sketch:
        raise HTTPException(400, "ยังไม่ได้เลือกไฟล์ที่จะแปลง")
    fmt = "kml" if req.fmt == "kml" and not rasters else "kmz"
    if req.budget_mb is None and rasters:
        try:
            convert.check_full_res([r["path"] for r in rasters])
        except ValueError as e:
            raise HTTPException(400, str(e))
    folders, counts = [], []
    prog = _task(req.task)
    vec_end = 0.1 if rasters else 0.9
    for j, (lay, opt) in enumerate(vecs):
        prog(j / len(vecs) * vec_end, f"ใส่พิกัด MGRS: {lay['name']}")
        xml, n = convert.vector_folder(lay, opt.color, req.mgrs_in_name, opt.label_field)
        folders.append(xml)
        counts.append({"name": lay["name"], "count": n})
    if has_sketch:
        xml, n = convert.sketch_folder(req.sketch, req.mgrs_in_name)
        folders.append(xml)
        counts.append({"name": "สิ่งที่วาดบนแผนที่", "count": n})
    bl = [VLAYERS[v.id] for v in req.vectors if v.id in VLAYERS]
    if has_sketch:
        bl.append({"bounds": convert.sketch_bounds(req.sketch)})
    bl += [{"bounds": _raster_bounds(r["path"])} for r in rasters]
    bounds4326 = convert.layer_bounds(bl)
    first = rasters[0]["name"] if rasters else (vecs[0][0]["name"] if vecs else "สิ่งที่วาดบนแผนที่")
    title = req.title.strip() or Path(first).stem
    out = convert.unique_path(folder, convert.safe_name(title), f".{fmt}")
    try:
        if fmt == "kml":
            prog(0.92, "บันทึกไฟล์ KML")
            res = convert.write_kml(out, title, folders, bounds4326, req.grid)
        else:
            res = kmz.build(out, title, [{"name": r["name"], "path": r["path"]} for r in rasters], folders,
                            budget_mb=req.budget_mb, bounds4326=bounds4326, with_grid=req.grid,
                            progress=_task(req.task, vec_end if not rasters else 0.1, 1.0), mode=req.mode)
    except Exception as e:  # noqa: BLE001
        traceback.print_exc()
        raise HTTPException(500, f"แปลงไฟล์ไม่สำเร็จ: {e}")
    return {"folder": str(folder), "files": [out.name], "path": str(out), "size_mb": res["size_mb"],
            "rasters": res["rasters"], "vectors": counts, "fmt": fmt}


@app.post("/api/sketch_kmz")
def sketch_kmz(req: SketchKmzReq):
    """สิ่งที่วาดบนแผนที่ (จุด/เส้น/รูปปิด) → KMZ ไฟล์เดียว"""
    folder = Path(req.folder)
    if not folder.is_dir():
        raise HTTPException(400, f"ไม่พบโฟลเดอร์ {folder}")
    if not req.sketch.get("features"):
        raise HTTPException(400, "ยังไม่มีสิ่งที่วาด")
    prog = _task(req.task)
    prog(0.2, "ใส่พิกัด MGRS")
    xml, n = convert.sketch_folder(req.sketch, req.mgrs_in_name)
    title = req.title.strip() or f"S.BorderWatch_วาด_{dt.datetime.now():%Y%m%d_%H%M}"
    out = convert.unique_path(folder, convert.safe_name(title), ".kmz")
    prog(0.6, "บันทึกไฟล์ KMZ")
    res = kmz.build(out, title, [], [xml], budget_mb=None,
                    bounds4326=convert.layer_bounds([{"bounds": convert.sketch_bounds(req.sketch)}]), with_grid=req.grid)
    return {"folder": str(folder), "files": [out.name], "size_mb": res["size_mb"], "count": n}


@app.post("/api/save_geojson")
def save_geojson(req: GeoJsonSaveReq):
    folder = Path(req.folder)
    if not folder.is_dir():
        raise HTTPException(400, f"ไม่พบโฟลเดอร์ {folder}")
    out = convert.unique_path(folder, convert.safe_name(req.name or f"S.BorderWatch_วาด_{dt.datetime.now():%Y%m%d_%H%M}"),
                              ".geojson")
    out.write_text(json.dumps(req.geojson, ensure_ascii=False, indent=1), encoding="utf-8")
    return {"folder": str(folder), "files": [out.name]}


@app.post("/api/read_geojson")
def read_geojson(req: PathReq):
    p = Path(req.path)
    if p.suffix.lower() not in (".geojson", ".json"):
        raise HTTPException(400, "กรุณาเลือกไฟล์ .geojson")
    try:
        return json.loads(p.read_text(encoding="utf-8-sig"))
    except Exception as e:  # noqa: BLE001
        raise HTTPException(400, f"อ่านไฟล์ไม่ได้: {e}")


def _raster_bounds(path: str):
    _, b = kmz.raster_native_deg(path)
    return [[b[1], b[0]], [b[3], b[2]]]


def _desc(f: dict, area: str) -> str:
    c = f["center"]
    sc = f" · ความมั่นใจ {f['score']:.0%}" if f.get("score") else ""
    return f"<b>MGRS</b> {c['mgrs']}<br>{c['latlon']}<br>{area}{sc}"


_pick_lock = threading.Lock()


@app.post("/api/pick_folder")
def pick_folder(request: Request, body: dict):
    """หน้าต่างเลือกโฟลเดอร์ของ Windows สำหรับตอนเปิดผ่านเบราว์เซอร์ (เครื่องเดียวกันเท่านั้น)
    โปรแกรม .exe ใช้หน้าต่างของ pywebview อยู่แล้ว (app.py: choose_folder)"""
    if not request.client or request.client.host not in ("127.0.0.1", "::1"):
        raise HTTPException(403, "เลือกโฟลเดอร์ได้เฉพาะเครื่องที่รันโปรแกรม")
    import tkinter
    from tkinter import filedialog

    start = body.get("last") or ""
    if not Path(start).is_dir():
        start = str(Path.home() / "Documents")
    if not _pick_lock.acquire(blocking=False):
        raise HTTPException(409, "หน้าต่างเลือกโฟลเดอร์เปิดอยู่แล้ว")
    try:
        root = tkinter.Tk()
        root.withdraw()
        root.attributes("-topmost", True)  # ให้หน้าต่างขึ้นหน้าเบราว์เซอร์
        root.update()
        try:
            f = filedialog.askdirectory(parent=root, initialdir=start, mustexist=True,
                                        title=body.get("title") or "เลือกโฟลเดอร์ที่จะบันทึกไฟล์")
        finally:
            root.destroy()
    finally:
        _pick_lock.release()
    return {"folder": str(Path(f)) if f else None}


@app.post("/api/open_folder")
def open_folder(body: dict):
    p = body.get("folder")
    if p and Path(p).is_dir():
        os.startfile(p)  # noqa: S606  เปิดเฉพาะโฟลเดอร์ใน Explorer
    return {"ok": True}


# ----------------------------------------------------------------------------
# Pipeline
# ----------------------------------------------------------------------------

def _log(job: Job, msg: str):
    job.step = msg
    job.log.append(f"{time.strftime('%H:%M:%S')} {msg}")


def _prog(job: Job, a: float, b: float):
    """คืนฟังก์ชัน progress ที่แปลง 0..1 ให้อยู่ในช่วง a..b ของงานทั้งหมด"""
    def f(frac, msg):
        job.progress = a + (b - a) * max(0.0, min(1.0, frac))
        if msg != job.step:
            _log(job, msg)
    return f


def _period_composite(job: Job, label: str, aoi: dict, per: dict, sensor: str, grid, a: float, b: float):
    is_cancel = lambda: job.cancel  # noqa: E731
    p = _prog(job, a, b)
    if per.get("picks"):
        picked = [SCENE_CACHE[k] for k in per["picks"] if k in SCENE_CACHE]
        if not picked:
            raise RuntimeError("ไม่พบภาพที่เลือกไว้ กรุณาค้นหาภาพใหม่อีกครั้ง")
        p(0, f"ภาพ{label}: ใช้ภาพที่เลือกเอง {len(picked)} ภาพ")
        return stac.build_composite(picked, grid, p, is_cancel, fixed=True)

    dtr = stac.month_range(per["y1"], per["m1"], per["y2"], per["m2"])
    p(0, f"ภาพ{label}: กำลังค้นหาภาพดาวเทียม {dtr.replace('/', ' ถึง ')}")
    scenes = stac.search_scenes(aoi, dtr, sensor)
    for s in scenes:
        SCENE_CACHE[s.key] = s
    s2 = [s for s in scenes if s.sensor == "S2"]
    ls = [s for s in scenes if s.sensor == "LS"]
    if not scenes:
        raise RuntimeError(f"ไม่พบภาพ{label}ในช่วงเวลาที่เลือก ลองขยายช่วงเดือน")
    p(0.02, f"ภาพ{label}: พบ Sentinel-2 {len(s2)} วัน, Landsat {len(ls)} วัน")
    primary = s2 if s2 else ls
    mid = a + (b - a) * (0.75 if (s2 and ls) else 1.0)
    comp = None
    try:
        comp = stac.build_composite(primary, grid, _prog(job, a, mid), is_cancel)
    except stac.Cancelled:
        raise
    except RuntimeError:
        if not (s2 and ls):
            raise
    if s2 and ls and (comp is None or comp.coverage < 0.97):
        _log(job, f"ภาพ{label}: ยังมีเมฆบังบางส่วน → เติมด้วย Landsat")
        try:
            extra = stac.build_composite(ls, grid, _prog(job, mid, b), is_cancel, max_dates=4)
            comp = extra if comp is None else stac.fill_gaps(comp, extra)
        except RuntimeError:
            if comp is None:
                raise
    return comp


def _drone_period(d: dict) -> dict:
    """ช่วงเวลาดาวเทียมรอบวันที่บินโดรน (±45 วัน) ใช้ทำแผนที่น้ำอ้างอิง"""
    day = dt.date.fromisoformat(d) if d else dt.date.today()
    a, b = day - dt.timedelta(days=45), min(day + dt.timedelta(days=45), dt.date.today())
    return {"y1": a.year, "m1": a.month, "y2": b.year, "m2": b.month}


def _season(months: tuple[int, int]) -> str:
    """แล้ง (พ.ย.-เม.ย.) / ฝน (พ.ค.-ต.ค.) ตามเดือนกึ่งกลางช่วง"""
    m1, m2 = months
    mid = m1 if m2 < m1 else (m1 + m2) // 2
    return "rain" if 5 <= mid <= 10 else "dry"


def _period_label(s: dict) -> str:
    th = ["ม.ค.", "ก.พ.", "มี.ค.", "เม.ย.", "พ.ค.", "มิ.ย.", "ก.ค.", "ส.ค.", "ก.ย.", "ต.ค.", "พ.ย.", "ธ.ค."]
    if s["kind"] == "drone":
        if s.get("date"):
            y, m, d = (int(x) for x in s["date"].split("-"))
            return f"โดรน {d} {th[m - 1]} {y + 543}"
        return "โดรน"
    a, b = f"{th[s['m1'] - 1]} {s['y1'] + 543}", f"{th[s['m2'] - 1]} {s['y2'] + 543}"
    return a if a == b else f"{a} – {b}"


def _run_job(job: Job):
    try:
        if job.req["mode"] == "timeseries":
            _run_timeseries(job)
        else:
            _run_pair(job)
        job.progress = 1.0
        _log(job, "เสร็จสิ้น")
        job.state = "done"
    except (stac.Cancelled, detect.Cancelled):
        job.state = "cancelled"
        _log(job, "ยกเลิกแล้ว")
    except Exception as e:  # noqa: BLE001
        job.state = "error"
        job.error = str(e)
        job.log.append(traceback.format_exc())


def _run_timeseries(job: Job):
    from core import timeseries

    r = job.req
    t = r["ts"]
    aoi = _geom(r["aoi"])
    res = timeseries.run(aoi, t["y1"], t["y2"], t["m1"], t["m2"], WORK_DIR, job.id, _prog(job, 0, 0.98),
                         lambda: job.cancel)
    c = shape(aoi).centroid
    job.result = {"mode": "timeseries", "timeseries": res, "bounds": res["bounds"], "aoi": aoi,
                  "center": coords.describe(c.x, c.y), "area": _check_aoi(r["aoi"]),
                  "shoreline": res["compare"], "created": dt.datetime.now().strftime("%d/%m/%Y %H:%M"),
                  "warnings": ["พื้นที่เกาะ/สันดอนขึ้นกับระดับน้ำในวันที่ถ่ายภาพ ปีที่น้ำมากเกาะจะดูเล็กลงหรือจมหาย "
                               "ควรดูแนวโน้มหลายปีประกอบ ไม่ใช่ปีเดียว"]}


def _run_pair(job: Job):
    r = job.req
    aoi = _geom(r["aoi"])
    old_s, new_s = r["old"], r["new"]
    kinds = (old_s["kind"], new_s["kind"])
    warnings = []
    params = change.Params(min_area_rai=r["min_area_rai"], sensitivity=r["sensitivity"])
    res_extra = {}

    if kinds == ("sat", "sat"):
        out = _pair_sat(job, aoi, old_s, new_s, params, warnings)
    elif kinds == ("drone", "drone"):
        out = _pair_drone(job, aoi, old_s, new_s, warnings)
    else:
        out = _pair_mixed(job, aoi, old_s, new_s, params, warnings)
    res_extra.update(out)

    from rasterio.warp import transform_bounds

    feats = job.files.get("feats", [])
    gb = job.files["grid_bounds"]
    b = transform_bounds(job.files["grid_crs"], "EPSG:4326", *gb)
    c = shape(aoi).centroid
    objs = {}
    for when in ("old", "new"):
        lst = job.files.get(f"objects_{when}")
        if lst is not None:
            objs[when] = {"features": _fc(lst, ("id", "cls", "name", "color", "area_m2", "score", "center")),
                          "summary": detect.summary(lst)}
    job.result = {
        "mode": "pair",
        "kinds": {"old": kinds[0], "new": kinds[1]},
        "bounds": [[b[1], b[0]], [b[3], b[2]]],
        "aoi": aoi,
        "center": coords.describe(c.x, c.y),
        "layers": {"old": f"{job.id}_old", "new": f"{job.id}_new"},
        "changes": _fc(feats, ("id", "cls", "name", "color", "area_rai", "center")),
        "summary": change.summary(feats),
        "objects": objs or None,
        "warnings": warnings,
        "area": _check_aoi(r["aoi"], "drone" in kinds),
        "created": dt.datetime.now().strftime("%d/%m/%Y %H:%M"),
        **res_extra,
    }


def _fc(feats, keys):
    return {"type": "FeatureCollection", "features": [
        {"type": "Feature", "geometry": mapping(f["geom"]), "properties": {k: f.get(k) for k in keys}} for f in feats]}


def _side_info(s: dict, comp=None, extra=None) -> dict:
    d = {"kind": s["kind"], "label": _period_label(s), "period": s if s["kind"] == "sat" else None}
    if comp is not None:
        d.update({"scenes": comp.scenes, "sensors": sorted(stac.SENSOR_NAME[x] for x in comp.sensors),
                  "coverage": round(comp.coverage * 100, 1)})
    if extra:
        d.update(extra)
    return d


# ---------------- ดาวเทียม ↔ ดาวเทียม ----------------

def _pair_sat(job, aoi, old_s, new_s, params, warnings) -> dict:
    r = job.req
    grid, g_utm = stac.make_grid(aoi)
    amask = stac.aoi_mask(grid, g_utm)
    _log(job, f"พื้นที่ {grid.width * 10 / 1000:.1f} × {grid.height * 10 / 1000:.1f} กม. (ระบบพิกัด {grid.crs})")
    old = _period_composite(job, "เก่า", aoi, old_s, r["sensor"], grid, 0.0, 0.33)
    new = _period_composite(job, "ใหม่", aoi, new_s, r["sensor"], grid, 0.33, 0.66)
    old.valid &= amask
    new.valid &= amask
    _log(job, "กำลังตรวจหาจุดเปลี่ยนแปลง")
    job.progress = 0.67
    both = old.valid & new.valid
    cls = change.classify(old.bands, new.bands, both, params)
    feats = change.polygonize(cls, grid.transform, grid.crs)
    job.files.update(feats=feats, grid_bounds=grid.bounds, grid_crs=grid.crs)
    job.files["change"] = str(export.write_change_raster(cls, grid, WORK_DIR / f"{job.id}_change.tif"))
    _log(job, f"พบจุดเปลี่ยนแปลง {len(feats)} จุด")
    out = {}
    if r.get("shoreline"):
        wo = shoreline.water_mndwi(old.bands, both)
        wn = shoreline.water_mndwi(new.bands, both)
        if wo.sum() + wn.sum() > 50:
            out["shoreline"] = shoreline.to_json(shoreline.analyze(wo, wn, both, grid.transform, grid.crs))
    lo, hi = render.stretch_params(old.bands, new.bands, valid_masks=[old.valid, new.valid])
    dev = _sat_display(job, "old", old, grid, lo, hi, 0.70)
    _sat_display(job, "new", new, grid, lo, hi, 0.85)
    if (old.coverage < 0.9) or (new.coverage < 0.9):
        warnings.append("บางส่วนของพื้นที่ยังมีเมฆบัง (แสดงเป็นช่องว่าง) ลองขยายช่วงเดือนเพื่อให้ได้ภาพครบ")
    if "LS" in old.sensors or "LS" in new.sensors:
        warnings.append("มีการใช้ภาพ Landsat (ละเอียด 30 ม.) ร่วมด้วย รายละเอียดอาจน้อยกว่าปกติ")
    if _season((old_s["m1"], old_s["m2"])) != _season((new_s["m1"], new_s["m2"])):
        warnings.append("ภาพเก่าและใหม่อยู่คนละฤดู ผลประเภท 'พื้นที่เกษตร' และ 'น้ำ' อาจคลาดเคลื่อน")
    if r.get("detect_buildings") or r.get("detect_objects"):
        warnings.append("การตรวจหาอาคาร/ยานพาหนะ/เรือ ต้องใช้ภาพโดรนหรือภาพละเอียด ≤ 1 ม. (ดาวเทียม 10 ม. ละเอียดไม่พอ)")
    out.update(device=dev, use_ai=r.get("use_ai", True), old=_side_info(old_s, old), new=_side_info(new_s, new))
    return out


def _sat_display(job, key, comp, grid, lo, hi, a) -> str:
    """ภาพดาวเทียมสำหรับแสดงผล (AI 2.5 ม. หรือ 10 ม.)"""
    if job.cancel:
        raise stac.Cancelled()
    label = "เก่า" if key == "old" else "ใหม่"
    dev = "-"
    if job.req.get("use_ai", True):
        srp = WORK_DIR / f"{job.id}_sr_{key}.tif"
        _prog(job, a, a + 0.13)(0, f"ภาพ{label}: AI เพิ่มความละเอียด 10 ม. → 2.5 ม.")
        res = sr.super_resolve(comp.bands, comp.valid, grid.transform, grid.crs, srp,
                               _prog(job, a, a + 0.13), lambda: job.cancel)
        dev = res["device"]
        job.files[f"sr_{key}"] = str(srp)
        rgb = render.make_display(srp, WORK_DIR / f"{job.id}_rgb_{key}.tif", lo, hi)
    else:
        rgb = render.write_rgb10(comp.bands, comp.valid, grid.transform, grid.crs,
                                 WORK_DIR / f"{job.id}_rgb_{key}.tif", lo, hi)
    job.files[f"rgb_{key}"] = str(rgb)
    LAYERS[f"{job.id}_{key}"] = {"path": str(rgb), "render": {"indexes": (1, 2, 3)}}
    return dev


# ---------------- GeoAI ----------------

def _geoai(job, path: str, label: str, key: str, bounds_utm, crs, a: float, b: float):
    """ตรวจอาคาร + ยานพาหนะ/เรือ บนภาพละเอียดสูง → job.files[objects_<key>] (+ prob อาคารสำหรับเทียบ)"""
    r = job.req
    if detect.native_gsd(path) > detect.MAX_GSD:
        return None
    feats, prob = [], None
    mid = (a + b) / 2
    if r.get("detect_buildings") and detect.models_available()["buildings"]:
        rgb, valid, tr, c = detect.read_rgb_at(path, detect.BLD_GSD, bounds_utm, crs)
        prob = detect.building_prob_tta(rgb, valid, _prog(job, a, mid if r.get("detect_objects") else b),
                                        lambda: job.cancel)
        feats += detect.building_polygons(prob, tr, c)
        prob = (prob, tr)
    if r.get("detect_objects") and detect.models_available()["objects"]:
        gsd = max(detect.OBJ_GSD, detect.native_gsd(path))
        rgb, valid, tr, c = detect.read_rgb_at(path, gsd, bounds_utm, crs)
        feats += detect.objects(rgb, valid, tr, progress=_prog(job, mid, b), cancel=lambda: job.cancel)
    feats = detect.finalize(feats, crs)
    job.files[f"objects_{key}"] = feats
    s = detect.summary(feats)
    _log(job, f"ภาพ{label}: AI พบ " + (", ".join(f"{x['name']} {x['count']}" for x in s) or "ไม่พบวัตถุ"))
    return prob


# ---------------- โดรน ↔ โดรน ----------------

def _pair_drone(job, aoi, old_s, new_s, warnings) -> dict:
    r = job.req
    do, dn = DRONES[old_s["drone_id"]], DRONES[new_s["drone_id"]]
    inter = shape(do["footprint"]).intersection(shape(dn["footprint"])).intersection(shape(aoi))
    if inter.is_empty or inter.area <= 0:
        raise RuntimeError("ภาพโดรนทั้งสองห้วงไม่ซ้อนทับกันในพื้นที่ที่เลือก")
    aoi2 = mapping(inter)
    _prog(job, 0, 0.05)(0, "จัดตำแหน่งภาพโดรน 2 ห้วงให้ตรงกัน (co-registration)")
    reg = drone.coregister(do["path"], dn["path"], aoi2, _prog(job, 0, 0.08))
    if not reg["ok"]:
        warnings.append(f"จัดตำแหน่งภาพอัตโนมัติไม่มั่นใจ (ค่าความเชื่อมั่น {reg['confidence']}) จึงใช้พิกัดเดิมของไฟล์ "
                        "อาจเกิดจุดเปลี่ยนหลอกตามขอบวัตถุ")
        reg.update(dx=0.0, dy=0.0)
    else:
        _log(job, f"ภาพใหม่เลื่อน {reg['dx']:+.2f} ม. (ตะวันออก), {reg['dy']:+.2f} ม. (เหนือ) → ปรับให้ตรงแล้ว")
    new_aligned = drone.shifted_vrt(dn["display"], reg["dx"], reg["dy"], WORK_DIR)
    new_aligned_src = drone.shifted_vrt(dn["path"], reg["dx"], reg["dy"], WORK_DIR)
    shift = (-reg["dx"], -reg["dy"])
    gsd = max(do["gsd"], dn["gsd"], 0.10)
    g = drone.make_grid(aoi2, gsd)
    _log(job, f"วิเคราะห์ที่ความละเอียด {g['gsd']:.2f} ม. ({g['width']}×{g['height']} พิกเซล)")
    a, ma = drone.read_to_grid(do["path"], g)
    b, mb = drone.read_to_grid(dn["path"], g, shift=shift)
    from rasterio.features import geometry_mask

    amask = geometry_mask([mapping(g["geom_utm"])], out_shape=(g["height"], g["width"]), transform=g["transform"], invert=True)
    valid = ma & mb & amask
    job.files.update(grid_bounds=g["bounds"], grid_crs=g["crs"])

    # GeoAI ทั้ง 2 ห้วง
    bld_o = bld_n = None
    if r.get("detect_buildings") or r.get("detect_objects"):
        po = _geoai(job, do["path"], "เก่า", "old", g["bounds"], g["crs"], 0.10, 0.40)
        pn = _geoai(job, new_aligned_src, "ใหม่", "new", g["bounds"], g["crs"], 0.40, 0.70)
        if po is not None and pn is not None:
            from scipy import ndimage as ndi

            def to_grid(p):
                z = (g["height"] / p[0].shape[0], g["width"] / p[0].shape[1])
                return ndi.zoom(p[0], z, order=1)[:g["height"], :g["width"]]
            bld_o, bld_n = to_grid(po), to_grid(pn)
            # อาคารใหม่ = อาคารในภาพใหม่ที่ไม่ซ้อนกับอาคารเดิม
            old_b = [f for f in job.files.get("objects_old", []) if f["cls"] == "building"]
            for f in job.files.get("objects_new", []):
                if f["cls"] == "building":
                    f["is_new"] = not any(f["geom_utm"].intersects(o["geom_utm"]) for o in old_b)
    # DSM
    dz = None
    if old_s.get("dsm_id") and new_s.get("dsm_id") and old_s["dsm_id"] in DRONES and new_s["dsm_id"] in DRONES:
        _log(job, "คำนวณความสูงที่เปลี่ยนจาก DSM")
        dz = drone.dsm_diff(DRONES[old_s["dsm_id"]]["path"], DRONES[new_s["dsm_id"]]["path"], g, shift)
    # น้ำ (ใช้ดาวเทียมช่วงวันที่บินเป็นตัวอย่าง)
    wo = wn = None
    out = {}
    if r.get("shoreline"):
        try:
            wo, wn = _drone_water(job, aoi2, g, a, b, valid, old_s, new_s)
        except Exception as e:  # noqa: BLE001
            warnings.append(f"ทำแผนที่น้ำไม่ได้ (ต้องใช้อินเทอร์เน็ต): {str(e)[:120]}")
    job.progress = 0.85
    _log(job, "ตรวจหาจุดเปลี่ยนแปลงจากภาพโดรน")
    p = change.Params(min_area_rai=r["drone_min_m2"] / 1600, sensitivity=r["sensitivity"],
                      agri_min_rai=max(r["drone_min_m2"] * 5, 100) / 1600)
    cls = drone.classify_pair(a, b, valid, g["gsd"], p, dz=dz, water_old=wo, water_new=wn, bld_old=bld_o, bld_new=bld_n)
    feats = change.polygonize(cls, g["transform"], g["crs"], simplify_m=max(0.3, g["gsd"] * 2))
    job.files["feats"] = feats
    _log(job, f"พบจุดเปลี่ยนแปลง {len(feats)} จุด")
    if wo is not None and wo.sum() + wn.sum() > 50:
        out["shoreline"] = shoreline.to_json(shoreline.analyze(wo, wn, valid, g["transform"], g["crs"]))
    # ชั้นแสดงผล
    job.files.update(rgb_old=do["display"], rgb_new=new_aligned, rgb_is_source=True)
    LAYERS[f"{job.id}_old"] = {"path": do["display"], "render": {"indexes": (1, 2, 3)}}
    LAYERS[f"{job.id}_new"] = {"path": new_aligned, "render": {"indexes": (1, 2, 3)}}
    if not old_s.get("date") or not new_s.get("date"):
        warnings.append("ไม่ทราบวันที่บินโดรน กรุณาใส่วันที่ในขั้นที่ 1 เพื่อให้รายงานถูกต้อง")
    out.update(device=detect.device_name(), use_ai=False,
               registration=reg, analysis_gsd=round(g["gsd"], 3),
               old=_side_info(old_s, extra={"file": do["name"], "gsd": do["gsd"]}),
               new=_side_info(new_s, extra={"file": dn["name"], "gsd": dn["gsd"]}))
    return out


def _drone_water(job, aoi2, g, a, b, valid, old_s, new_s):
    """แผนที่น้ำของภาพโดรนแต่ละห้วง: ใช้น้ำจาก Sentinel-2 ช่วงวันบินเป็นตัวอย่างสอน แล้วจำแนกด้วยสีภาพโดรน"""
    from rasterio.enums import Resampling
    from rasterio.warp import reproject

    grid10, _ = stac.make_grid(aoi2)
    outs = []
    for s, img, lab in ((old_s, a, "เก่า"), (new_s, b, "ใหม่")):
        per = _drone_period(s.get("date"))
        _log(job, f"ภาพ{lab}: ดึงแผนที่น้ำจาก Sentinel-2 ช่วงวันบิน")
        comp = stac.build_composite(
            stac.search_scenes(aoi2, stac.month_range(per["y1"], per["m1"], per["y2"], per["m2"]), "S2"),
            grid10, None, lambda: job.cancel, max_dates=3)
        w10 = shoreline.water_mndwi(comp.bands, comp.valid).astype(np.uint8)
        prior = np.zeros((g["height"], g["width"]), np.uint8)
        reproject(w10, prior, src_transform=grid10.transform, src_crs=grid10.crs, dst_transform=g["transform"],
                  dst_crs=g["crs"], resampling=Resampling.nearest)
        outs.append(drone.water_from_prior(img, valid, prior.astype(bool)))
    return outs[0], outs[1]


# ---------------- ดาวเทียม ↔ โดรน (ผสม) ----------------

def _pair_mixed(job, aoi, old_s, new_s, params, warnings) -> dict:
    """เทียบภาพต่างชนิด: แปลงทั้งคู่เป็นแผนที่สภาพพื้นที่ 10 ม. (น้ำ/พืช/ดินโล่ง) แล้วเทียบกัน"""
    r = job.req
    ds = old_s if old_s["kind"] == "drone" else new_s
    d = DRONES[ds["drone_id"]]
    inter = shape(d["footprint"]).intersection(shape(aoi))
    if inter.is_empty:
        raise RuntimeError("ภาพโดรนไม่อยู่ในพื้นที่ที่เลือก")
    aoi2 = mapping(inter)
    grid, g_utm = stac.make_grid(aoi2)
    amask = stac.aoi_mask(grid, g_utm)
    sat_s = new_s if ds is old_s else old_s
    sat_key = "new" if ds is old_s else "old"
    comp = _period_composite(job, "ดาวเทียม", aoi2, sat_s, r["sensor"], grid, 0.0, 0.4)
    comp.valid &= amask
    gd = {"crs": grid.crs, "transform": grid.transform, "width": grid.width, "height": grid.height, "gsd": 10.0}
    rgb10, mv = drone.read_to_grid(d["path"], gd)
    valid = comp.valid & mv & amask
    # แผนที่สภาพพื้นที่ของแต่ละด้าน
    sat_ind = change.indices(comp.bands)
    sat_w = shoreline.water_mndwi(comp.bands, valid)
    sat_veg = np.nan_to_num(sat_ind["ndvi"]) > 0.4
    _log(job, "จำแนกน้ำ/พืชในภาพโดรน")
    gf = drone.make_grid(aoi2, max(d["gsd"], 1.0))
    rgbf, mvf = drone.read_to_grid(d["path"], gf)
    from rasterio.enums import Resampling
    from rasterio.warp import reproject

    prior = np.zeros((gf["height"], gf["width"]), np.uint8)
    reproject(sat_w.astype(np.uint8), prior, src_transform=grid.transform, src_crs=grid.crs,
              dst_transform=gf["transform"], dst_crs=gf["crs"], resampling=Resampling.nearest)
    wf = drone.water_from_prior(rgbf, mvf, prior.astype(bool)).astype(np.float32)
    dw = np.zeros(sat_w.shape, np.float32)
    reproject(wf, dw, src_transform=gf["transform"], src_crs=gf["crs"], dst_transform=grid.transform,
              dst_crs=grid.crs, resampling=Resampling.average)
    drone_w = dw > 0.5
    drone_veg = drone.rgb_features(rgb10)["exg"] > 0.05
    if ds is old_s:
        wo, wn, vo, vn = drone_w, sat_w, drone_veg, sat_veg
    else:
        wo, wn, vo, vn = sat_w, drone_w, sat_veg, drone_veg
    cls = np.zeros(valid.shape, np.uint8)
    cls[~vo & vn & ~wn] = 4
    cls[vo & ~vn & ~wn & ~wo] = 1
    cls[~wo & wn] = 3
    cls[wo & ~wn] = 7
    cls[~valid] = 0
    cls = change.clean(cls, params)
    feats = change.polygonize(cls, grid.transform, grid.crs)
    job.files.update(feats=feats, grid_bounds=grid.bounds, grid_crs=grid.crs)
    job.files["change"] = str(export.write_change_raster(cls, grid, WORK_DIR / f"{job.id}_change.tif"))
    _log(job, f"พบจุดเปลี่ยนแปลง {len(feats)} จุด")
    out = {}
    if r.get("shoreline") and wo.sum() + wn.sum() > 50:
        out["shoreline"] = shoreline.to_json(shoreline.analyze(wo, wn, valid, grid.transform, grid.crs))
    # GeoAI บนภาพโดรน
    dkey = "old" if ds is old_s else "new"
    if r.get("detect_buildings") or r.get("detect_objects"):
        _geoai(job, d["path"], "โดรน", dkey, grid.bounds, grid.crs, 0.45, 0.70)
    # ภาพแสดงผล
    lo, hi = render.stretch_params(comp.bands, valid_masks=[comp.valid])
    dev = _sat_display(job, sat_key, comp, grid, lo, hi, 0.72)
    job.files[f"rgb_{dkey}"] = d["display"]
    job.files["rgb_is_source"] = True
    LAYERS[f"{job.id}_{dkey}"] = {"path": d["display"], "render": {"indexes": (1, 2, 3)}}
    warnings.append("เทียบภาพต่างชนิด (ดาวเทียม 10 ม. กับโดรน) ใช้ได้กับการเปลี่ยนแปลงขนาดใหญ่ เช่น ขอบเกาะ/ตลิ่ง "
                    "การถางพื้นที่ — รายละเอียดเล็กกว่า 10 ม. ดูจากภาพด้วยตา")
    out.update(device=dev, use_ai=r.get("use_ai", True),
               old=_side_info(old_s, comp if sat_key == "old" else None,
                              None if sat_key == "old" else {"file": d["name"], "gsd": d["gsd"]}),
               new=_side_info(new_s, comp if sat_key == "new" else None,
                              None if sat_key == "new" else {"file": d["name"], "gsd": d["gsd"]}))
    return out


# ----------------------------------------------------------------------------
# ภาพรายงาน
# ----------------------------------------------------------------------------

def _report_png(job: Job, key: str, max_size: int, outline: bool) -> bytes:
    import rasterio
    import shapely
    from PIL import Image, ImageDraw, ImageFont

    from core.paths import font_path

    path = job.files[key]
    arr = render.read_rgb_preview(Path(path), max_size)
    img = Image.fromarray(arr).convert("RGB")
    if outline and job.files.get("feats"):
        with rasterio.open(path) as src:
            sx = img.width / src.width
            sy = img.height / src.height
            inv = ~src.transform
            tr = coords.transformer(4326, src.crs)
        d = ImageDraw.Draw(img)
        try:
            font = ImageFont.truetype(str(font_path(True)), max(14, img.width // 60))
        except OSError:
            font = ImageFont.load_default()
        for f in job.files["feats"]:
            g = shapely.transform(f["geom"], lambda xy: np.column_stack(tr.transform(xy[:, 0], xy[:, 1])))
            polys = list(g.geoms) if g.geom_type == "MultiPolygon" else [g]
            for pg in polys:
                pts = [((inv * (x, y))[0] * sx, (inv * (x, y))[1] * sy) for x, y in pg.exterior.coords]
                if len(pts) > 2:
                    d.line(pts + [pts[0]], fill=f["color"], width=max(2, img.width // 500))
            c = g.representative_point()
            px, py = inv * (c.x, c.y)
            d.text((px * sx, py * sy), str(f["id"]), fill="white", font=font, anchor="mm",
                   stroke_width=3, stroke_fill="black")
    buf = io.BytesIO()
    img.save(buf, "PNG", optimize=False)
    return buf.getvalue()


# หน้าจอโปรแกรม (ต้อง mount หลัง route อื่น)
app.mount("/", StaticFiles(directory=str(WEB_DIR), html=True), name="web")
