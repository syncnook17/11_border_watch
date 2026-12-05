"""ดาวเทียมย้อนหลังหลายปี (Time series): ภาพรายปี + พื้นที่น้ำ/ดิน/เกาะ ในช่วงเดือนเดียวกันทุกปี

ใช้ Sentinel-2 ตั้งแต่ 2016 และ Landsat 8/9 สำหรับปี 2013–2015 (หรือปีที่ Sentinel-2 ไม่มีภาพ)
"""
from __future__ import annotations

from pathlib import Path
from typing import Callable

import numpy as np

from . import shoreline, stac


def run(aoi: dict, y1: int, y2: int, m1: int, m2: int, work: Path, job_id: str,
        progress: Callable[[float, str], None], cancel: Callable[[], bool]) -> dict:
    grid, g_utm = stac.make_grid(aoi)
    amask = stac.aoi_mask(grid, g_utm)
    years = list(range(y1, y2 + 1))
    rows, waters = [], {}
    px_rai = 100.0 / 1600.0
    for i, y in enumerate(years):
        if cancel():
            raise stac.Cancelled()
        a, b = i / len(years), (i + 1) / len(years)

        def p(f, m, a=a, b=b, y=y):
            progress(a + (b - a) * f, f"ปี พ.ศ. {y + 543}: {m}")

        ya, yb = (y, y) if m2 >= m1 else (y - 1, y)  # ช่วงข้ามปี เช่น พ.ย.–ก.พ.
        dtr = stac.month_range(ya, m1, yb, m2)
        try:
            sc = stac.search_scenes(aoi, dtr, "S2" if y >= 2016 else "LS")
            if not sc and y >= 2016:
                sc = stac.search_scenes(aoi, dtr, "LS")
            if not sc:
                rows.append({"year": y, "ok": False, "message": "ไม่มีภาพ"})
                continue
            comp = stac.build_composite(sc, grid, p, cancel, max_dates=3, target_obs=2)
        except stac.Cancelled:
            raise
        except Exception as e:  # noqa: BLE001
            rows.append({"year": y, "ok": False, "message": str(e)[:200]})
            continue
        valid = comp.valid & amask
        w = shoreline.water_mndwi(comp.bands, valid)
        waters[y] = (w, valid)
        isl = shoreline.islands(w, valid, min_px=4)
        sizes = np.bincount(isl.ravel())[1:] if isl.max() else np.array([])
        png = work / f"{job_id}_ts_{y}.png"
        _save_png(comp.bands, valid, w, png)
        rows.append({
            "year": y, "ok": True, "period": dtr,
            "sensor": ", ".join(sorted(stac.SENSOR_NAME[s] for s in comp.sensors)),
            "scenes": len(comp.scenes), "coverage": round(float(valid.mean() / max(amask.mean(), 1e-6)) * 100, 1),
            "water_rai": round(float(w.sum()) * px_rai, 1),
            "land_rai": round(float((valid & ~w).sum()) * px_rai, 1),
            "island_count": int(len(sizes)),
            "island_rai": round(float(sizes.sum()) * px_rai, 1),
            "largest_island_rai": round(float(sizes.max()) * px_rai, 1) if len(sizes) else 0.0,
            "image": png.name,
            "shore": _shore_geojson(w, valid, grid),
        })
    from rasterio.warp import transform_bounds

    b = transform_bounds(grid.crs, "EPSG:4326", *grid.bounds)
    res = {"rows": rows, "bounds": [[b[1], b[0]], [b[3], b[2]]], "compare": None}
    ok = [y for y in years if y in waters]
    if len(ok) >= 2:
        (wo, vo), (wn, vn) = waters[ok[0]], waters[ok[-1]]
        res["compare"] = shoreline.to_json(shoreline.analyze(wo, wn, vo & vn, grid.transform, grid.crs))
        res["compare"]["years"] = [ok[0], ok[-1]]
    return res


def _save_png(bands: dict, valid: np.ndarray, water: np.ndarray, path: Path) -> None:
    """ภาพสีจริงแบบคงที่ (ค่าสะท้อน 0–0.25) ให้ทุกปีเทียบกันได้"""
    from PIL import Image

    rgb = np.stack([bands[k] for k in ("R", "G", "B")], -1)
    x = np.clip(np.nan_to_num(rgb) / 0.25, 0, 1) ** 0.8
    a = (x * 255).astype(np.uint8)
    alpha = np.where(valid, 255, 0).astype(np.uint8)
    Image.fromarray(np.dstack([a, alpha]), "RGBA").save(path)


def _shore_geojson(w, valid, grid):
    import shapely
    from rasterio.features import shapes
    from shapely.geometry import mapping, shape

    from .coords import transformer

    tr = transformer(grid.crs, 4326)
    lines = []
    for g, _ in shapes(w.astype(np.uint8), mask=w, transform=grid.transform):
        p = shape(g).simplify(10)
        if p.area >= 400:
            lines.append(shapely.transform(p.boundary, lambda xy: np.column_stack(tr.transform(xy[:, 0], xy[:, 1]))))
    return mapping(shapely.union_all(lines)) if lines else None
