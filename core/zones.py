"""แจ้งเตือนในแนวกันชน (buffer) ของเส้นเขตแดน/เขตหวงห้าม และการบุกรุกเกาะดอน/ตลิ่ง"""
from __future__ import annotations

import numpy as np
import shapely
from shapely.geometry import mapping, shape

from .coords import transformer, utm_epsg


def _utm(geoms4326):
    c = shapely.union_all(geoms4326).centroid
    epsg = utm_epsg(c.x, c.y)
    f = transformer(4326, epsg)
    b = transformer(epsg, 4326)

    def to(g):
        return shapely.transform(g, lambda xy: np.column_stack(f.transform(xy[:, 0], xy[:, 1])))

    def back(g):
        return shapely.transform(g, lambda xy: np.column_stack(b.transform(xy[:, 0], xy[:, 1])))

    return to, back


def evaluate(items: list[dict], zone_geojson: dict, buffer_m: float, islands_geojson: list | None = None) -> dict:
    """items: [{"ref", "group", "name", "color", "geometry"(GeoJSON 4326), "center"}]

    zone_geojson: เส้นเขตแดน/รูปเขตหวงห้าม (GeoJSON geometry หรือ FeatureCollection)
    → alerts เรียงจากใกล้เส้นที่สุด + รูปแนวกันชน
    """
    if zone_geojson.get("type") == "FeatureCollection":
        zg = shapely.union_all([shape(f["geometry"]) for f in zone_geojson["features"] if f.get("geometry")])
    elif zone_geojson.get("type") == "Feature":
        zg = shape(zone_geojson["geometry"])
    else:
        zg = shape(zone_geojson)
    geoms = [shape(it["geometry"]) for it in items]
    to, back = _utm([zg] + geoms) if geoms else _utm([zg])
    zu = to(zg)
    buf = zu.buffer(buffer_m)
    alerts = []
    for it, g in zip(items, geoms):
        gu = to(g)
        d = float(gu.distance(zu))
        if d <= buffer_m:
            inside = zg.geom_type in ("Polygon", "MultiPolygon") and gu.intersects(zu)
            alerts.append({k: it[k] for k in ("ref", "group", "name", "color", "center") if k in it}
                          | {"dist_m": round(d, 1), "inside": bool(inside)})
    alerts.sort(key=lambda a: a["dist_m"])
    island_hits = []
    if islands_geojson:
        isl = [(i, to(shape(g))) for i, g in enumerate(islands_geojson) if g]
        for it, g in zip(items, geoms):
            gu = to(g)
            for i, ig in isl:
                if gu.intersects(ig.buffer(20)):
                    island_hits.append({k: it[k] for k in ("ref", "group", "name", "color", "center") if k in it}
                                       | {"island": i + 1})
                    break
    return {"buffer": mapping(back(buf)), "alerts": alerts, "island_hits": island_hits,
            "buffer_m": buffer_m}
