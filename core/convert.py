"""เครื่องมือแปลงไฟล์สำหรับมือถือ (ไม่ต้องผ่านการวิเคราะห์การเปลี่ยนแปลง)

- ภาพ (GeoTIFF / JP2 / แผนที่สแกน JPG+world file) → KMZ SuperOverlay ขนาดไม่เกินงบ (ส่ง LINE ได้)
- เวกเตอร์ (KML/KMZ/SHP/GeoJSON/GPX/CSV) → KML/KMZ ที่ใส่พิกัดทหาร MGRS (WGS84 10 หลัก) ในชื่อและคำอธิบาย
    จุด      : MGRS ของจุด
    พื้นที่   : MGRS จุดกึ่งกลาง + ขนาดพื้นที่ (ไร่ / ตร.ม.)
    เส้น      : MGRS จุดกึ่งกลาง (ในชื่อ) + จุดเริ่ม/จุดสิ้นสุด + ความยาว (ในคำอธิบาย)
- รวมหลายชั้น (หลายภาพ + หลายชั้นเวกเตอร์ + กริด MGRS) เป็นไฟล์เดียว แต่ละชั้นเปิด/ปิดได้ใน Google Earth
"""
from __future__ import annotations

import html
import re
from functools import lru_cache
from pathlib import Path

import numpy as np
import shapely
from pyproj import Transformer
from shapely.geometry import Point, shape

from . import coords, kmz

MGRS_PREC = 5          # 10 หลัก = 1 เมตร
FULL_RES_MAX_PX = 300e6  # ความละเอียดเต็มเกินนี้ → หน่วยความจำไม่พอ ให้เลือกจำกัดขนาด

# ชื่อฟิลด์ที่มักใช้เป็นชื่อจุด (KML จาก Google Earth = "Name")
_NAME_FIELDS = ("name", "ชื่อ", "label", "title", "id")
# ฟิลด์ที่ไม่ต้องแสดงในคำอธิบาย
_SKIP_FIELDS = {"description", "timestamp", "begin", "end", "altitudemode", "tessellate", "extrude",
                "visibility", "draworder", "icon", "snippet"}


# ----------------------------------------------------------------------------
# คำนวณพิกัด / ขนาด
# ----------------------------------------------------------------------------

@lru_cache(maxsize=8)
def _tr(src: int, dst: int) -> Transformer:
    return Transformer.from_crs(src, dst, always_xy=True)


def _utm_tr(lon: float, lat: float) -> Transformer:
    return _tr(4326, coords.utm_epsg(lon, lat))


def shp_transform(func, g):
    """ฉายรูปทรงด้วย pyproj (แบบ vectorized)"""
    return shapely.transform(g, lambda xy: np.column_stack(func(xy[:, 0], xy[:, 1])))


def _center(g) -> Point:
    c = g.centroid
    # พื้นที่รูปเว้า/หลายก้อน จุด centroid อาจอยู่นอกรูป → ใช้จุดที่อยู่ในรูปแทน
    if g.geom_type in ("Polygon", "MultiPolygon") and not g.contains(c):
        c = g.representative_point()
    return c


def _line_parts(g) -> list:
    if g.geom_type == "LineString":
        return [g]
    if g.geom_type == "MultiLineString":
        return list(g.geoms)
    return []


def _mid_on_line(g, utm) -> Point:
    """จุดกึ่งกลางตามความยาวเส้น (บนเส้นจริง)"""
    parts = _line_parts(g)
    gu = shp_transform(utm.transform, g)
    if len(parts) == 1:
        p = gu.interpolate(0.5, normalized=True)
    else:
        longest = max(gu.geoms, key=lambda x: x.length)
        p = longest.interpolate(0.5, normalized=True)
    x, y = utm.transform(p.x, p.y, direction="INVERSE")
    return Point(x, y)


def fmt_length(m: float) -> str:
    return f"{m / 1000:,.2f} กม." if m >= 1000 else f"{m:,.0f} ม."


def fmt_area(m2: float) -> str:
    rai = m2 / 1600
    if rai >= 1:
        return f"{rai:,.2f} ไร่ ({m2:,.0f} ตร.ม.)"
    return f"{m2:,.0f} ตร.ม."


def measure(g) -> dict:
    """คืนข้อมูลพิกัดทหารของรูปทรง 1 รูป"""
    c0 = g.centroid if not g.is_empty else Point(0, 0)
    utm = _utm_tr(c0.x, c0.y)
    t = g.geom_type
    info: dict = {"kind": "point"}
    if t in ("Point", "MultiPoint"):
        p = g if t == "Point" else g.geoms[0]
        info["label_pt"] = p
        if t == "MultiPoint" and len(g.geoms) > 1:
            info["kind"] = "multipoint"
            info["points"] = [coords.to_mgrs(q.x, q.y, MGRS_PREC) for q in list(g.geoms)[:50]]
    elif t in ("LineString", "MultiLineString"):
        parts = _line_parts(g)
        info["kind"] = "line"
        info["label_pt"] = _mid_on_line(g, utm)
        s, e = parts[0].coords[0], parts[-1].coords[-1]
        info["start"] = coords.to_mgrs(s[0], s[1], MGRS_PREC)
        info["end"] = coords.to_mgrs(e[0], e[1], MGRS_PREC)
        info["length_m"] = shp_transform(utm.transform, g).length
    elif t in ("Polygon", "MultiPolygon"):
        info["kind"] = "polygon"
        info["label_pt"] = _center(g)
        info["area_m2"] = shp_transform(utm.transform, g).area
        info["perimeter_m"] = shp_transform(utm.transform, g.boundary).length
    else:  # GeometryCollection
        info["label_pt"] = c0
    p = info["label_pt"]
    d = coords.describe(p.x, p.y)
    info["mgrs"] = coords.to_mgrs(p.x, p.y, MGRS_PREC)
    info["utm"] = d["utm"]
    info["latlon"] = d["latlon"]
    return info


# ----------------------------------------------------------------------------
# KML
# ----------------------------------------------------------------------------

def _clean_desc(v) -> str:
    """คำอธิบายเดิมจาก KML อาจเป็น HTML → เก็บไว้แต่ตัดสคริปต์ออก"""
    s = str(v or "")
    s = re.sub(r"(?is)<script.*?</script>", "", s)
    return s.replace("]]>", "]]&gt;")


def feature_name(props: dict, label_field: str | None, idx: int, kind: str) -> str:
    v = props.get(label_field) if label_field else None
    if v in (None, ""):
        low = {str(k).lower(): k for k in props}
        for f in _NAME_FIELDS:
            if f in low and props[low[f]] not in (None, ""):
                v = props[low[f]]
                break
    if v in (None, ""):
        v = {"line": "เส้น", "polygon": "พื้นที่"}.get(kind, "จุด") + f" {idx}"
    return str(v).strip()


def describe_html(info: dict, props: dict) -> str:
    rows = []
    k = info["kind"]
    head = {"polygon": "MGRS จุดกึ่งกลาง", "line": "MGRS จุดกึ่งกลางเส้น"}.get(k, "MGRS")
    rows.append((head, f"<b>{info['mgrs']}</b>"))
    if k == "line":
        rows += [("MGRS จุดเริ่ม", info["start"]), ("MGRS จุดสิ้นสุด", info["end"]),
                 ("ความยาว", fmt_length(info["length_m"]))]
    if k == "polygon":
        rows += [("พื้นที่", fmt_area(info["area_m2"])), ("ความยาวรอบรูป", fmt_length(info["perimeter_m"]))]
    if k == "multipoint":
        rows += [(f"จุดที่ {i + 1}", m) for i, m in enumerate(info["points"])]
    rows += [("UTM", info["utm"]), ("Lat, Lon", info["latlon"])]
    other = [(str(a), b) for a, b in props.items()
             if not str(a).startswith("_") and str(a).lower() not in _SKIP_FIELDS and a != "photo"
             and b not in (None, "")]
    t = "".join(f"<tr><td>{html.escape(a)}</td><td>{b}</td></tr>" for a, b in rows)
    t += "".join(f"<tr><td>{html.escape(a)}</td><td>{html.escape(str(b))}</td></tr>" for a, b in other[:30])
    out = f'<table border="1" cellpadding="3" style="border-collapse:collapse">{t}</table><small>พิกัด WGS84</small>'
    low = {str(a).lower(): a for a in props}
    if "description" in low and props[low["description"]]:
        out += "<hr>" + _clean_desc(props[low["description"]])
    return out


def _style(sid: str, color: str, kind_point_icon: bool = True) -> str:
    c = kmz._kml_color(color)
    return (f'<Style id="{sid}"><LineStyle><color>{c}</color><width>2.5</width></LineStyle>'
            f'<PolyStyle><color>{kmz._kml_color(color, 60)}</color></PolyStyle>'
            f'<IconStyle><color>{c}</color><scale>{0.9 if kind_point_icon else 0.5}</scale>'
            f'<Icon><href>http://maps.google.com/mapfiles/kml/shapes/placemark_circle.png</href></Icon></IconStyle>'
            f'<LabelStyle><scale>0.85</scale></LabelStyle></Style>')


_HEX = re.compile(r"#[0-9a-fA-F]{6}")


def vector_folder(layer: dict, color: str, mgrs_in_name: bool = True, label_field: str | None = None,
                  color_key: str | None = None, folder_name: str | None = None) -> tuple[str, int]:
    """ชั้นเวกเตอร์ → KML <Folder> พร้อม MGRS (คืน xml, จำนวนรายการ)
    color_key: ชื่อ property ที่เก็บสีของแต่ละรายการ (เช่น สิ่งที่วาดบนแผนที่) ถ้าไม่มีใช้ color"""
    styles: dict[str, str] = {}
    head: list[str] = []
    items: list[str] = []

    def sid_for(c: str, line: bool) -> str:
        if c not in styles:
            k = f"s{layer['id']}_{len(styles)}"
            styles[c] = k
            head.extend([_style(k + "p", c, True), _style(k + "l", c, False)])
        return styles[c] + ("l" if line else "p")

    n = 0
    for i, f in enumerate(layer["geojson"]["features"], 1):
        if not f.get("geometry"):
            continue
        try:
            g = shape(f["geometry"])
        except Exception:  # noqa: BLE001
            continue
        if g.is_empty:
            continue
        props = f.get("properties") or {}
        info = measure(g)
        name = feature_name(props, label_field or layer.get("label_field"), i, info["kind"])
        if mgrs_in_name:
            name = f"{name} | {info['mgrs']}"
        geom = kmz._geom_kml(g)
        c = props.get(color_key) if color_key else None
        c = c if isinstance(c, str) and _HEX.fullmatch(c) else color
        style = sid_for(c, info["kind"] in ("line", "polygon"))
        if info["kind"] in ("line", "polygon"):
            # ใส่จุดป้ายชื่อตรงกึ่งกลาง เพื่อให้เห็น MGRS บนแผนที่มือถือ
            p = info["label_pt"]
            pt = f"<Point><coordinates>{p.x:.7f},{p.y:.7f},0</coordinates></Point>"
            geom = f"<MultiGeometry>{geom.removeprefix('<MultiGeometry>').removesuffix('</MultiGeometry>')}{pt}</MultiGeometry>"
        items.append(f"<Placemark><name>{html.escape(name)}</name><styleUrl>#{style}</styleUrl>"
                     f"<description><![CDATA[{describe_html(info, props)}]]></description>{geom}</Placemark>")
        n += 1
    return kmz.folder(folder_name or f"{layer['name']} ({n})", head + items), n


# ----------------------------------------------------------------------------
# สิ่งที่วาดบนแผนที่ (จุด / เส้น / รูปปิด) → KML โฟลเดอร์เดียว แยกตามชนิด
# ----------------------------------------------------------------------------

SKETCH_KINDS = (("Point", "จุด", "#ff3b30"), ("LineString", "เส้น", "#ffd60a"), ("Polygon", "พื้นที่", "#00e5ff"))


def sketch_folder(fc: dict, mgrs_in_name: bool = True, name: str = "สิ่งที่วาดบนแผนที่") -> tuple[str, int]:
    """GeoJSON FeatureCollection (properties: name, description, color) → (KML <Folder>, จำนวน)"""
    groups: dict[str, list] = {k: [] for k, _, _ in SKETCH_KINDS}
    for f in (fc or {}).get("features", []):
        g = f.get("geometry") or {}
        key = str(g.get("type", "")).replace("Multi", "")
        if key not in groups:
            continue
        p = f.get("properties") or {}
        groups[key].append({"type": "Feature", "geometry": g, "properties": {
            "name": p.get("name") or "",
            "description": html.escape(str(p.get("description") or "")).replace("\n", "<br>"),
            "_color": p.get("color")}})
    subs, total = [], 0
    for key, th, default in SKETCH_KINDS:
        feats = groups[key]
        if not feats:
            continue
        lay = {"id": "sk" + key[0], "name": th, "label_field": "name",
               "geojson": {"type": "FeatureCollection", "features": feats}}
        xml, n = vector_folder(lay, default, mgrs_in_name, "name", color_key="_color", folder_name=f"{th} ({len(feats)})")
        subs.append(xml)
        total += n
    return kmz.folder(name, subs), total


def sketch_bounds(fc: dict):
    """bounds ของสิ่งที่วาด แบบ Leaflet [[s,w],[n,e]]"""
    gs = [shape(f["geometry"]) for f in (fc or {}).get("features", []) if f.get("geometry")]
    if not gs:
        return None
    w, s_, e, n = shapely.total_bounds(gs)
    return [[s_, w], [n, e]]


def layer_bounds(layers: list[dict]):
    """bounds ของหลายชั้น ([[s,w],[n,e]] แบบ Leaflet) → (w, s, e, n)"""
    bs = [l["bounds"] for l in layers if l.get("bounds")]
    if not bs:
        return None
    return (min(b[0][1] for b in bs), min(b[0][0] for b in bs), max(b[1][1] for b in bs), max(b[1][0] for b in bs))


def write_kml(out: Path, title: str, folders_xml: list[str], bounds4326=None, with_grid: bool = True) -> dict:
    doc = ['<?xml version="1.0" encoding="UTF-8"?><kml xmlns="http://www.opengis.net/kml/2.2"><Document>',
           f"<name>{html.escape(title)}</name><open>1</open>", *folders_xml]
    if with_grid and bounds4326:
        doc.append(kmz.mgrs_folder(bounds4326))
    doc.append("</Document></kml>")
    out.write_text("".join(doc), encoding="utf-8")
    return {"path": str(out), "size_mb": round(out.stat().st_size / 1e6, 2), "rasters": []}


def check_full_res(paths: list[str]) -> None:
    """ความละเอียดเต็มของภาพใหญ่มากจะใช้หน่วยความจำเกิน → แจ้งให้เลือกจำกัดขนาด"""
    for p in paths:
        native, b = kmz.raster_native_deg(p)
        px = (b[2] - b[0]) * (b[3] - b[1]) / native ** 2
        if px > FULL_RES_MAX_PX:
            raise ValueError(f"ภาพ {Path(p).name} ใหญ่เกินกว่าจะทำความละเอียดเต็มได้ "
                             f"(~{px / 1e6:,.0f} ล้านพิกเซล) กรุณาเลือกขนาดไฟล์ไม่เกิน 20 MB หรือ 50 MB")


def safe_name(s: str) -> str:
    s = re.sub(r'[\\/:*?"<>|\r\n\t]+', "_", (s or "").strip()).strip(" .")
    return s[:80] or "S.BorderWatch"


def unique_path(folder: Path, base: str, ext: str) -> Path:
    p = folder / f"{base}{ext}"
    i = 2
    while p.exists():
        p = folder / f"{base}_{i}{ext}"
        i += 1
    return p

