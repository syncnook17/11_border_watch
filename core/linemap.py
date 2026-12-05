"""ภาพแผนที่สำหรับส่ง LINE: ภาพเดียว ภาพก่อนอยู่บน ภาพหลังอยู่ล่าง ความละเอียดสูง (ซูมในมือถือได้ไม่แตก)

องค์ประกอบ: ชื่อแผนที่ · ชื่อบริเวณ · แผนที่ภาพก่อน/ภาพหลัง (กริด MGRS ตัวเลขขอบแบบแผนที่ทหาร + ขีดย่อย ·
เข็มทิศ · มาตราส่วน · ขอบเขตพื้นที่ตรวจสอบ · จุดเปลี่ยนแปลงพร้อมหมายเลข · สิ่งที่วาดบนแผนที่) ·
คำอธิบายสัญลักษณ์ · ข้อมูลแผนที่

การวาดใช้ "หน่วยหน้า" กว้าง 1080 แล้วขยายจริง × SCALE ตอนวาด (ตัวอักษร เส้น ภาพ คมทุกส่วน)
"""
from __future__ import annotations

import functools
import io
import math
from pathlib import Path

import numpy as np
from PIL import Image, ImageColor, ImageDraw, ImageFont

from . import render
from .coords import to_mgrs, transformer, utm_epsg
from .paths import FONT_DIR, WEB_DIR

SCALE = 2              # ภาพจริงกว้าง 1080 × 2 = 2160 px
W = 1080               # ความกว้างหน้า (หน่วยหน้า)
COLLAR = 92            # ขอบขาวรอบแผนที่สำหรับตัวเลขกริด
MAX_MAP_H = 760        # ความสูงแผนที่แต่ละภาพสูงสุด (หน่วยหน้า)
TAG_MAX = 80           # แสดงหมายเลขเฉพาะจุดใหญ่สุด N จุด (จุดเรียงตามขนาดอยู่แล้ว)
JPEG_QUALITY = 90
BLACK, RED, WHITE, GREY = (13, 13, 13), (200, 16, 46), (255, 255, 255), (90, 90, 90)
YELLOW = (255, 214, 10)
GRID_STEPS = (100, 200, 500, 1000, 2000, 5000, 10000, 20000)
TEAM = "กองกำลังสุรศักดิ์มนตรี · RAVEN UAV TEAM"


@functools.lru_cache(maxsize=64)
def _font(size: float, weight: str = "Regular") -> ImageFont.FreeTypeFont:
    """ขนาดเป็นหน่วยหน้า (ขยาย × SCALE ให้เอง)"""
    return ImageFont.truetype(str(FONT_DIR / f"Sarabun-{weight}.ttf"), max(1, round(size * SCALE)))


class _SD:
    """ImageDraw ที่รับพิกัด/ความหนาเป็นหน่วยหน้า แล้วขยาย × SCALE"""

    def __init__(self, im: Image.Image):
        self.d = ImageDraw.Draw(im, "RGBA")

    @staticmethod
    def _xy(xy):
        flat = []
        for v in xy:
            if isinstance(v, (tuple, list)):
                flat += [v[0] * SCALE, v[1] * SCALE]
            else:
                flat.append(v * SCALE)
        return flat

    @staticmethod
    def _w(w):
        return max(1, round(w * SCALE))

    def line(self, xy, fill=None, width=1, joint=None):
        self.d.line(self._xy(xy), fill=fill, width=self._w(width), joint=joint)

    def rectangle(self, xy, fill=None, outline=None, width=1):
        self.d.rectangle(self._xy(xy), fill=fill, outline=outline, width=self._w(width))

    def rounded_rectangle(self, xy, radius, fill=None, outline=None, width=1):
        self.d.rounded_rectangle(self._xy(xy), radius * SCALE, fill=fill, outline=outline, width=self._w(width))

    def ellipse(self, xy, fill=None, outline=None, width=1):
        self.d.ellipse(self._xy(xy), fill=fill, outline=outline, width=self._w(width))

    def polygon(self, xy, fill=None, outline=None, width=1):
        self.d.polygon(self._xy(xy), fill=fill, outline=outline, width=self._w(width))

    def text(self, xy, text, font, fill=None, anchor=None, stroke_width=0, stroke_fill=None):
        self.d.text((xy[0] * SCALE, xy[1] * SCALE), text, font=font, fill=fill, anchor=anchor,
                    stroke_width=round(stroke_width * SCALE), stroke_fill=stroke_fill)

    def textlength(self, text, font):
        return self.d.textlength(text, font=font) / SCALE


def _rgb(h: str | None, default=(200, 16, 46)) -> tuple[int, int, int]:
    try:
        return ImageColor.getrgb(h)[:3]
    except (ValueError, TypeError, AttributeError):
        return default


def _fit(d: _SD, text: str, size: int, weight: str, max_w: float, min_size: int = 12):
    """ลดขนาดตัวอักษรจนข้อความกว้างไม่เกิน max_w"""
    while size > min_size and d.textlength(text, font=_font(size, weight)) > max_w:
        size -= 1
    return _font(size, weight)


def _dashed(d, pts, color, width, dash=9.0):
    for a, b in zip(pts, pts[1:]):
        L = math.dist(a, b)
        n = max(2, int(L // dash))
        for i in range(0, n, 2):
            d.line([(a[0] + (b[0] - a[0]) * i / n, a[1] + (b[1] - a[1]) * i / n),
                    (a[0] + (b[0] - a[0]) * (i + 1) / n, a[1] + (b[1] - a[1]) * (i + 1) / n)], fill=color, width=width)


def _cross(pl, axis: int, val: float):
    """จุดที่เส้น pl ตัดเส้น x=val (axis 0) หรือ y=val (axis 1) → ค่าพิกัดอีกแกน"""
    for p, q in zip(pl, pl[1:]):
        a, b = p[axis] - val, q[axis] - val
        if a == b:
            continue
        if a * b <= 0:
            t = a / (a - b)
            return p[1 - axis] + (q[1 - axis] - p[1 - axis]) * t
    return None


def _polys(g):
    if g.geom_type == "Polygon":
        return [g]
    if g.geom_type == "MultiPolygon":
        return list(g.geoms)
    return []


def _len_th(m: float) -> str:
    return f"{m / 1000:,.1f} กม." if m >= 1000 else f"{m:,.0f} ม."


def _hit(a, b, pad=2):
    return a[0] < b[2] + pad and b[0] < a[2] + pad and a[1] < b[3] + pad and b[1] < a[3] + pad


def _halo_text(md, xy, text, font, color, anchor="mm"):
    """ตัวอักษรโปร่ง: สีตามประเภท ขอบดำจาง ไม่มีพื้นหลัง (ไม่บังภาพ)"""
    md.text(xy, text, font=font, fill=tuple(color[:3]) + (235,), anchor=anchor,
            stroke_width=1.5, stroke_fill=(0, 0, 0, 150))


class _Map:
    """ภาพพื้นหลัง + การแปลงพิกัด (ระบบพิกัดของภาพ ↔ หน่วยหน้าบนแผนที่ ↔ UTM)"""

    def __init__(self, tif: Path):
        import rasterio

        with rasterio.open(tif) as src:
            self.crs, self.tf, sw, sh = src.crs, src.transform, src.width, src.height
            self.res = abs(src.transform.a) if src.crs and src.crs.is_projected else None
        aspect = sh / sw
        self.MW, self.MH = W - 2 * COLLAR, round((W - 2 * COLLAR) * aspect)
        if self.MH > MAX_MAP_H:
            self.MH, self.MW = MAX_MAP_H, round(MAX_MAP_H / aspect)
        pw, ph = self.MW * SCALE, self.MH * SCALE
        arr = render.read_rgb_preview(tif, max(pw, ph))   # อ่านละเอียดเท่าที่ต้องใช้ (ไม่เกินภาพจริง)
        self.img = Image.fromarray(arr).convert("RGB").resize((pw, ph), Image.LANCZOS)
        self.kx, self.ky = self.MW / sw, self.MH / sh
        self.inv = ~self.tf
        cx, cy = self.tf * (sw / 2, sh / 2)
        self.lon, self.lat = transformer(self.crs, 4326).transform(cx, cy)
        self.epsg = utm_epsg(self.lon, self.lat)
        self.to_utm = transformer(self.crs, self.epsg)
        self.from_utm = transformer(self.epsg, self.crs)
        self.from_ll = transformer(4326, self.crs)

    def src_px(self, xs, ys):
        a, b, c, d, e, f = self.inv[:6]
        xs, ys = np.asarray(xs, float), np.asarray(ys, float)
        return (a * xs + b * ys + c) * self.kx, (d * xs + e * ys + f) * self.ky

    def px_src(self, px, py):
        return self.tf * (px / self.kx, py / self.ky)

    def ll_px(self, lons, lats):
        return self.src_px(*self.from_ll.transform(np.asarray(lons, float), np.asarray(lats, float)))

    def utm_px(self, es, ns):
        return self.src_px(*self.from_utm.transform(np.asarray(es, float), np.asarray(ns, float)))

    def utm_extent(self):
        t = np.linspace(0, 1, 40)
        px = np.concatenate([t * self.MW, np.full_like(t, self.MW), t * self.MW, np.zeros_like(t)])
        py = np.concatenate([np.zeros_like(t), t * self.MH, np.full_like(t, self.MH), t * self.MH])
        xs, ys = self.px_src(px, py)
        e, n = self.to_utm.transform(np.asarray(xs), np.asarray(ys))
        return float(np.min(e)), float(np.max(e)), float(np.min(n)), float(np.max(n))

    def m_per_px(self) -> float:
        y = self.MH * 0.9
        x0, y0 = self.px_src(self.MW * 0.25, y)
        x1, y1 = self.px_src(self.MW * 0.75, y)
        e0, n0 = self.to_utm.transform(x0, y0)
        e1, n1 = self.to_utm.transform(x1, y1)
        return math.hypot(e1 - e0, n1 - n0) / (self.MW * 0.5)

    def convergence(self) -> float:
        """มุมระหว่างทิศเหนือกริดกับทิศเหนือจริง (องศา)"""
        tr = transformer(4326, self.epsg)
        e0, n0 = tr.transform(self.lon, self.lat)
        e1, n1 = tr.transform(self.lon, self.lat + 0.01)
        return math.degrees(math.atan2(e1 - e0, n1 - n0))


def _mil_parts(v: float, sq: str, step: int, f_big, f_sup, f_sq):
    """ตัวเลขขอบกริด MGRS: เลขหลัก 2 ตัว (กม. ในจัตุรัส 100 กม.) เช่น 51 · มีอักษรจัตุรัสนำหน้าเมื่อ sq เช่น NB 50
    กริดทุก 100 ม. ต่อท้ายเลขร้อยเมตรตัวเล็ก เช่น 51⁵"""
    v = int(round(v))
    parts = [(sq + " ", f_sq, 0)] if sq else []
    parts.append((f"{(v % 100000) // 1000:02d}", f_big, 0))
    if step < 1000:
        parts.append((str((v % 1000) // 100), f_sup, -7))
    return parts


def _draw_parts(d, x, y, parts, align):
    widths = [d.textlength(t, font=f) for t, f, _ in parts]
    x -= {"l": 0, "m": sum(widths) / 2, "r": sum(widths)}[align]
    for (t, f, dy), w in zip(parts, widths):
        d.text((x, y + dy), t, font=f, fill=BLACK, anchor="ls")
        x += w


def _place_labels(md, tags, fboxes, keep_out, MW, MH):
    """หมายเลข/ชื่อ ชิดข้างวัตถุ ลองหลายตำแหน่งไม่ให้ทับกันเอง/วัตถุอื่น/เข็มทิศ/มาตราส่วน
    ไม่มีที่ว่างวางกลางวัตถุ (ยอมทับ)

    tags: [{key, text, color, bounds, rp}]
    """
    font = _font(17, "Bold")
    H = 22
    placed = list(keep_out)
    for t in tags:
        (x0, y0, x1, y1), (rx, ry), text = t["bounds"], t["rp"], t["text"]
        cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
        w = md.textlength(text, font=font) + 6
        others = [b for k, b in fboxes if k != t["key"]]
        spot = None
        for avoid in (placed + others, placed):
            for gap in (1, 8):
                for x, y in ((x1 + gap, y0 - gap - H), (x1 + gap, cy - H / 2), (cx - w / 2, y0 - gap - H),
                             (x0 - gap - w, y0 - gap - H), (x0 - gap - w, cy - H / 2), (cx - w / 2, y1 + gap),
                             (x1 + gap, y1 + gap), (x0 - gap - w, y1 + gap)):
                    rc = (x, y, x + w, y + H)
                    if rc[0] >= 2 and rc[1] >= 2 and rc[2] <= MW - 2 and rc[3] <= MH - 2 \
                            and not any(_hit(rc, o, 1) for o in avoid):
                        spot = rc
                        break
                if spot:
                    break
            if spot:
                break
        if not spot:
            spot = (rx - w / 2, ry - H / 2, rx + w / 2, ry + H / 2)
        _halo_text(md, ((spot[0] + spot[2]) / 2, (spot[1] + spot[3]) / 2), text, font, t["color"])
        placed.append(spot)


def _draw_sketch(md, sketch: dict | None, tr, MW, MH):
    """สิ่งที่ผู้ใช้วาด (ดิจิไทซ์) บนแผนที่: จุด / เส้น / พื้นที่ ตามสีที่ตั้งไว้ → (ป้าย, กรอบ, จำนวน)"""
    import shapely
    from shapely.geometry import shape

    tags, boxes, n = [], [], 0
    for i, ft in enumerate((sketch or {}).get("features") or []):
        try:
            g = shapely.transform(shape(ft["geometry"]), tr)
        except Exception:  # noqa: BLE001  (รูปทรงเสีย ข้ามไป)
            continue
        if g.is_empty:
            continue
        props = ft.get("properties") or {}
        col = _rgb(props.get("color") or props.get("stroke"))
        if g.geom_type == "Point":
            x, y = g.x, g.y
            md.ellipse((x - 9, y - 9, x + 9, y + 9), fill=col, outline=BLACK, width=2)
            md.ellipse((x - 3, y - 3, x + 3, y + 3), fill=WHITE)
            rp = (x, y)
        elif g.geom_type == "LineString":
            pts = list(g.coords)
            md.line(pts, fill=(0, 0, 0, 170), width=7, joint="curve")
            md.line(pts, fill=col, width=4, joint="curve")
            p = g.interpolate(0.5, normalized=True)
            rp = (p.x, p.y)
        else:
            for pg in _polys(g):
                pts = list(pg.exterior.coords)
                md.polygon(pts, fill=col + (45,))
                md.line(pts, fill=(0, 0, 0, 160), width=6, joint="curve")
                md.line(pts, fill=col, width=3, joint="curve")
            p = g.representative_point()
            rp = (p.x, p.y)
        n += 1
        key = f"s{i}"
        b = g.bounds
        boxes.append((key, b))
        name = str(props.get("name") or "").strip()
        if name and 0 <= rp[0] <= MW and 0 <= rp[1] <= MH:
            # เส้น/จุด: วางชื่อชิดจุดกึ่งกลาง (กรอบทั้งเส้นใหญ่เกินไป)
            tb = (rp[0] - 5, rp[1] - 5, rp[0] + 5, rp[1] + 5) if g.geom_type != "Polygon" else b
            tags.append({"key": key, "text": name, "color": WHITE, "bounds": tb, "rp": rp})
    return tags, boxes, n


def _draw_map(tif: Path, result: dict, feats: list[dict], before: bool, sketch: dict | None) -> dict:
    """วาดแผนที่ 1 ภาพ (ภาพก่อน/หลัง) พร้อมกริด จุดเปลี่ยน สิ่งที่วาด เข็มทิศ มาตราส่วน → ข้อมูลสำหรับวาดขอบ"""
    import shapely
    from shapely.geometry import shape

    m = _Map(Path(tif))
    MW, MH = m.MW, m.MH
    md = _SD(m.img)

    # ---- เส้นกริดหลัก
    minE, maxE, minN, maxN = m.utm_extent()
    span = max(maxE - minE, maxN - minN)
    step = next((s for s in GRID_STEPS if span / s <= 7), GRID_STEPS[-1])
    grid_e = list(range(math.ceil(minE / step) * step, int(maxE) + 1, step))
    grid_n = list(range(math.ceil(minN / step) * step, int(maxN) + 1, step))
    ts = np.linspace(-0.05, 1.05, 160)
    lines_e = {e: list(zip(*m.utm_px(np.full_like(ts, e), minN + ts * (maxN - minN)))) for e in grid_e}
    lines_n = {n: list(zip(*m.utm_px(minE + ts * (maxE - minE), np.full_like(ts, n)))) for n in grid_n}
    for pl in list(lines_e.values()) + list(lines_n.values()):
        md.line(pl, fill=(0, 0, 0, 110), width=2)
        md.line(pl, fill=(255, 255, 255, 200), width=0.7)

    # ---- ขอบเขตพื้นที่ตรวจสอบ
    aoi = result.get("aoi")
    if aoi:
        for pg in _polys(shape(aoi)):
            xs, ys = pg.exterior.coords.xy
            px, py = m.ll_px(xs, ys)
            _dashed(md, list(zip(px, py)), YELLOW + (255,), 3, 18)

    # ---- จุดเปลี่ยนแปลง: ภาพก่อน = กรอบเส้นประขาว · ภาพหลัง = สีตามประเภท
    tr = lambda xy: np.column_stack(m.ll_px(xy[:, 0], xy[:, 1]))  # noqa: E731
    tags, fboxes = [], []
    for f in feats:
        col = _rgb(f["color"])
        g = shapely.transform(f["geom"], tr)
        for pg in _polys(g):
            pts = list(pg.exterior.coords)
            if len(pts) < 3:
                continue
            if before:
                md.line(pts, fill=(0, 0, 0, 150), width=4)
                _dashed(md, pts, WHITE, 2, 6)
            else:
                md.polygon(pts, fill=col + (55,))
                md.line(pts, fill=(0, 0, 0, 160), width=5)
                md.line(pts, fill=col + (255,), width=3)
        if g.is_empty:
            continue
        fboxes.append((f["id"], g.bounds))
        if f["id"] <= TAG_MAX:
            rp = g.representative_point()
            tags.append({"key": f["id"], "text": str(f["id"]), "color": WHITE if before else col,
                         "bounds": g.bounds, "rp": (rp.x, rp.y)})

    # ---- สิ่งที่วาดบนแผนที่ (ดิจิไทซ์)
    sk_tags, sk_boxes, n_sketch = _draw_sketch(md, sketch, tr, MW, MH)

    # ---- เข็มทิศ (มุมขวาบน)
    nx, ny, r = MW - 52, 56, 36
    md.ellipse((nx - r, ny - r, nx + r, ny + r), fill=(255, 255, 255, 235), outline=BLACK, width=2)
    md.polygon([(nx, ny - 27), (nx - 12, ny + 12), (nx, ny + 5)], fill=BLACK)
    md.polygon([(nx, ny - 27), (nx + 12, ny + 12), (nx, ny + 5)], fill=RED)
    md.text((nx, ny + 21), "N", font=_font(18, "Bold"), fill=BLACK, anchor="mm")

    # ---- มาตราส่วน (มุมซ้ายล่าง)
    mpp = m.m_per_px()
    seg_m = next((s for s in (10, 20, 25, 50, 100, 200, 250, 500, 1000, 2000, 2500, 5000, 10000)
                  if s / mpp >= MW * 0.11), 10000)
    seg_px = seg_m / mpp
    fs = _font(15, "SemiBold")
    lab = [("0", "ls"), (f"{seg_m:,}" if seg_m < 1000 else f"{seg_m / 1000:g}", "ms"),
           (f"{2 * seg_m:,} ม." if 2 * seg_m < 2000 else f"{2 * seg_m / 1000:g} กม.", "ls")]
    sx, sy = 16, MH - 34
    tail = md.textlength(lab[2][0], font=fs)
    box = (sx - 8, sy - 26, sx + 2 * seg_px + tail + 10, sy + 18)
    md.rounded_rectangle(box, 4, fill=(255, 255, 255, 230))
    for i in range(2):
        md.rectangle((sx + i * seg_px, sy, sx + (i + 1) * seg_px, sy + 8), fill=BLACK if i == 0 else WHITE,
                     outline=BLACK, width=1.5)
    for i, (t, an) in enumerate(lab):
        md.text((sx + i * seg_px, sy - 5), t, font=fs, fill=BLACK, anchor=an)

    # ---- หมายเลขจุด / ชื่อสิ่งที่วาด (หลังสุด ไม่ให้ทับเข็มทิศ/มาตราส่วน)
    keep_out = [(nx - r - 4, ny - r - 4, nx + r + 4, ny + r + 4), box]
    _place_labels(md, sk_tags + tags, fboxes + sk_boxes, keep_out, MW, MH)

    return {"m": m, "MW": MW, "MH": MH, "step": step, "grid_e": grid_e, "grid_n": grid_n,
            "lines_e": lines_e, "lines_n": lines_n, "ext": (minE, maxE, minN, maxN), "n_sketch": n_sketch}


def _draw_edges(d: _SD, mp: dict, mx: float, my: float):
    """กรอบ + ตัวเลขขอบกริด MGRS (อักษรจัตุรัสที่เส้นแรก/เส้นที่เปลี่ยนจัตุรัส) + ขีดย่อยที่ขอบ"""
    m, MW, MH, step = mp["m"], mp["MW"], mp["MH"], mp["step"]
    minE, maxE, minN, maxN = mp["ext"]
    d.rectangle((mx - 1, my - 1, mx + MW, my + MH), outline=BLACK, width=2.5)

    ll_of = transformer(m.epsg, 4326)
    midE, midN = (minE + maxE) / 2, (minN + maxN) / 2

    def sq_at(e, n):  # อักษรจัตุรัส 100 กม. ของพิกัด UTM (e, n)
        lo, la = ll_of.transform(e, n)
        return to_mgrs(lo, la, 0)[4:6]

    sq_e = {e: sq_at(e + 1, midN) for e in mp["grid_e"]}
    sq_n = {n: sq_at(midE, n + 1) for n in mp["grid_n"]}
    f_big, f_sup, f_sq = _font(20, "Bold"), _font(13, "SemiBold"), _font(15, "Bold")
    lab_e = []
    for e in mp["grid_e"]:
        for edge_y, ytick, ybase, dy in ((0, my, my - 12, -8), (MH, my + MH, my + MH + 30, 8)):
            px = _cross(mp["lines_e"][e], 1, edge_y)
            if px is not None and 10 < px < MW - 10:
                lab_e.append((e, mx + px, ytick, ybase, dy))
    lab_n = []
    for n in mp["grid_n"]:
        for edge_x, xtick, xbase, dx, al in ((0, mx, mx - 12, -8, "r"), (MW, mx + MW, mx + MW + 12, 8, "l")):
            py = _cross(mp["lines_n"][n], 0, edge_x)
            if py is not None and 10 < py < MH - 10:
                lab_n.append((n, my + py, xtick, xbase, dx, al))
    ve = sorted({v[0] for v in lab_e})
    vn = sorted({v[0] for v in lab_n}, reverse=True)
    show_e = {e: sq_e[e] for i, e in enumerate(ve) if i == 0 or sq_e[e] != sq_e[ve[i - 1]]}
    show_n = {n: sq_n[n] for i, n in enumerate(vn) if i == 0 or sq_n[n] != sq_n[vn[i - 1]]}
    for e, px, ytick, ybase, dy in lab_e:
        d.line((px, ytick, px, ytick + dy), fill=BLACK, width=2)
        _draw_parts(d, px, ybase, _mil_parts(e, show_e.get(e, ""), step, f_big, f_sup, f_sq), "m")
    for n, py, xtick, xbase, dx, al in lab_n:
        d.line((xtick, py, xtick + dx, py), fill=BLACK, width=2)
        _draw_parts(d, xbase, py + 7, _mil_parts(n, show_n.get(n, ""), step, f_big, f_sup, f_sq), al)

    # ขีดย่อยที่ขอบกรอบ: ทุก 1/10 ของกริด (1/5 ถ้ากริดเป็น 2, 5) · ขีดยาวที่ครึ่งกริด
    sub = step // (10 if str(step)[0] == "1" else 5)
    tt = np.linspace(-0.05, 1.05, 24)
    for v in range(math.ceil(minE / sub) * sub, int(maxE) + 1, sub):
        if v % step:
            ln = 10 if v % (step // 2) == 0 else 5
            pl = list(zip(*m.utm_px(np.full_like(tt, v), minN + tt * (maxN - minN))))
            for edge_y, ytick, sg in ((0, my, -1), (MH, my + MH, 1)):
                px = _cross(pl, 1, edge_y)
                if px is not None and 0 < px < MW:
                    d.line((mx + px, ytick, mx + px, ytick + sg * ln), fill=BLACK, width=1)
    for v in range(math.ceil(minN / sub) * sub, int(maxN) + 1, sub):
        if v % step:
            ln = 10 if v % (step // 2) == 0 else 5
            pl = list(zip(*m.utm_px(minE + tt * (maxE - minE), np.full_like(tt, v))))
            for edge_x, xtick, sg in ((0, mx, -1), (MW, mx + MW, 1)):
                py = _cross(pl, 0, edge_x)
                if py is not None and 0 < py < MH:
                    d.line((xtick, my + py, xtick + sg * ln, my + py), fill=BLACK, width=1)
    return sub, list(dict.fromkeys(list(sq_e.values()) + list(sq_n.values())))


def _src_text(side: dict, m: _Map) -> str:
    t = "ภาพโดรน" if side.get("kind") == "drone" else (", ".join(side.get("sensors") or []) or "ภาพดาวเทียม")
    return t + (f" · {m.res:g} ม./พิกเซล" if m.res else "")


def render_line_map(tif_old: Path, tif_new: Path, result: dict, feats: list[dict], area_name: str = "",
                    sketch: dict | None = None) -> bytes:
    """แผนที่ส่ง LINE ภาพเดียว: ภาพก่อน (บน) + ภาพหลัง (ล่าง) → JPEG bytes
    sketch = GeoJSON สิ่งที่วาดบนแผนที่ (แสดงทั้ง 2 ภาพ)"""
    from shapely.geometry import shape

    maps = {"old": _draw_map(tif_old, result, feats, True, sketch),
            "new": _draw_map(tif_new, result, feats, False, sketch)}
    mn = maps["new"]
    m = mn["m"]
    minE, maxE, minN, maxN = mn["ext"]

    # ---------------- ข้อความคำอธิบาย / ข้อมูลแผนที่
    sums = [s for s in result.get("summary", []) if s.get("count")]
    objs = ((result.get("objects") or {}).get("new") or {}).get("summary") or []
    obj_line = ("วัตถุที่ AI ตรวจพบ (ภาพหลัง): " + " · ".join(f"{o['name']} {o['count']}" for o in objs)) if objs else ""
    n_sketch = mn["n_sketch"]
    left_rows = (len(sums) or 1) + 4 + bool(obj_line) + bool(n_sketch) + (len(feats) > TAG_MAX)

    gzd = to_mgrs(m.lon, m.lat, 0)  # "47Q MU  "
    ex = to_mgrs(m.lon, m.lat, 3)   # "47Q NB 515 705" (ละเอียด 100 ม.)
    ex_e, ex_n = ex.split()[2], ex.split()[3]
    aoi = result.get("aoi")
    a0, a1, b0, b1 = minE, maxE, minN, maxN
    if aoi:
        tu = transformer(4326, m.epsg)
        xs, ys = [], []
        for pg in _polys(shape(aoi)):
            e, n = tu.transform(*map(np.asarray, pg.exterior.coords.xy))
            xs += list(e)
            ys += list(n)
        a0, a1, b0, b1 = min(xs), max(xs), min(ys), max(ys)
    area = result.get("area") or {}
    size_txt = f"{_len_th(a1 - a0)} × {_len_th(b1 - b0)}"
    if area.get("area_rai"):
        size_txt += f" (≈ {area['area_rai']:,.0f} ไร่)"
    o_side, n_side = result.get("old") or {}, result.get("new") or {}

    # ---------------- ความสูงหน้า
    HEAD, FOOT = 178, 46
    SEC_H, TOP_LAB, BOT_LAB = 34, 40, 44
    blocks, y = [], HEAD + 22
    for k in ("old", "new"):
        mp = maps[k]
        mx, my = (W - mp["MW"]) / 2, y + SEC_H + TOP_LAB
        blocks.append((k, mp, mx, my, y))
        y = my + mp["MH"] + BOT_LAB + 14
    LEG_TOP = y + 10
    info_n = 9
    LEG_H = 48 + max(left_rows * 32 + 24, info_n * 32) + 16
    H = LEG_TOP + LEG_H + FOOT
    page = Image.new("RGB", (round(W * SCALE), round(H * SCALE)), WHITE)
    d = _SD(page)

    # ---------------- หัว: พื้นดำ เส้นแดง ตรา 2 อัน
    d.rectangle((0, 0, W, HEAD), fill=BLACK)
    d.rectangle((0, HEAD - 6, W, HEAD), fill=RED)
    x = W - 22
    for name in ("raven.png", "emblem.png"):
        try:
            im = Image.open(WEB_DIR / "img" / name).convert("RGBA")
        except OSError:
            continue
        h = 118
        w = im.width * h / im.height
        im = im.resize((round(w * SCALE), round(h * SCALE)), Image.LANCZOS)
        x -= w
        page.paste(im, (round(x * SCALE), round(22 * SCALE)), im)
        x -= 14
    text_w = x - 28 - 10
    title = "แผนที่แสดงการเปลี่ยนแปลงพื้นที่"
    d.text((28, 18), title, font=_fit(d, title, 28, "Bold", text_w), fill=WHITE)
    if area_name.strip():
        t = "บริเวณ " + area_name.strip()
        d.text((28, 56), t, font=_fit(d, t, 34, "Bold", text_w), fill=WHITE)
    t = f"ภาพก่อน {o_side.get('label', '')}   →   ภาพหลัง {n_side.get('label', '')}"
    d.text((28, 124), t, font=_fit(d, t, 20, "SemiBold", text_w), fill=(225, 225, 225), anchor="lm")
    created = result.get("created", "")
    try:  # dd/mm/yyyy HH:MM → พ.ศ.
        dd, hh = created.split(" ")
        dmy = dd.split("/")
        created = f"{dmy[0]}/{dmy[1]}/{int(dmy[2]) + 543} {hh}"
    except (ValueError, IndexError):
        pass
    d.text((28, 142), f"จัดทำ {created}", font=_font(17), fill=(255, 107, 125))

    # ---------------- แผนที่ 2 ภาพ
    subs, squares = [], [gzd[4:6]]
    for k, mp, mx, my, y0 in blocks:
        before = k == "old"
        side = o_side if before else n_side
        tag = "ภาพก่อน" if before else "ภาพหลัง"
        ft = _font(20, "Bold")
        tw = d.textlength(tag, font=ft)
        d.rounded_rectangle((28, y0 + 2, 28 + tw + 26, y0 + 32), 4, fill=BLACK if before else RED)
        d.text((41, y0 + 17), tag, font=ft, fill=WHITE, anchor="lm")
        d.text((28 + tw + 40, y0 + 17), f"{side.get('label', '')}  ·  {_src_text(side, mp['m'])}",
               font=_font(19, "SemiBold"), fill=BLACK, anchor="lm")
        page.paste(mp["m"].img, (round(mx * SCALE), round(my * SCALE)))
        sub, sq = _draw_edges(d, mp, mx, my)
        subs.append(sub)
        squares += sq
    squares = list(dict.fromkeys(squares))

    # ---------------- คำอธิบายสัญลักษณ์
    y = LEG_TOP
    colL, colR = 28, 570
    for cx0, t in ((colL, "คำอธิบายสัญลักษณ์"), (colR, "ข้อมูลแผนที่")):
        d.rectangle((cx0, y, cx0 + 4, y + 30), fill=RED)
        d.text((cx0 + 14, y + 15), t, font=_font(24, "Bold"), fill=BLACK, anchor="lm")
    y += 48
    fr, fsb = _font(19), _font(19, "SemiBold")
    lw = colR - 30 - colL - 42
    yy = y
    if not feats:
        d.text((colL + 42, yy), "ไม่พบการเปลี่ยนแปลงในพื้นที่ตรวจสอบ", font=fr, fill=BLACK, anchor="lm")
        yy += 32
    for s in sums:
        col = _rgb(s["color"])
        d.rectangle((colL, yy - 10, colL + 30, yy + 10), fill=col + (90,), outline=col, width=3)
        cnt = f"{s['count']} จุด · {s['area_rai']:,.1f} ไร่"
        cw = d.textlength(cnt, font=fsb)
        d.text((colL + 42, yy), s["name"], font=_fit(d, s["name"], 19, "Regular", lw - cw - 12), fill=BLACK,
               anchor="lm")
        d.text((colR - 30, yy), cnt, font=fsb, fill=BLACK, anchor="rm")
        yy += 32
    if obj_line:
        d.text((colL, yy), obj_line, font=_fit(d, obj_line, 17, "Regular", colR - 30 - colL), fill=GREY,
               anchor="lm")
        yy += 32
    yy += 4
    d.line((colL, yy, colR - 30, yy), fill=(220, 220, 220), width=1)
    yy += 20
    # ภาพก่อน: กรอบเส้นประขาว
    d.rectangle((colL, yy - 11, colL + 30, yy + 11), fill=(60, 70, 55))
    _dashed(d, [(colL + 5, yy - 6), (colL + 25, yy - 6), (colL + 25, yy + 6), (colL + 5, yy + 6), (colL + 5, yy - 6)],
            WHITE, 2, 4)
    d.text((colL + 42, yy), "ตำแหน่งจุดเปลี่ยนแปลงบนภาพก่อน", font=fr, fill=BLACK, anchor="lm")
    yy += 32
    _dashed(d, [(colL, yy), (colL + 30, yy)], (230, 180, 0), 3, 5)
    d.text((colL + 42, yy), "ขอบเขตพื้นที่ตรวจสอบ", font=fr, fill=BLACK, anchor="lm")
    yy += 32
    d.line((colL, yy, colL + 30, yy), fill=(120, 120, 120), width=2)
    d.text((colL + 42, yy), f"เส้นกริด ทุก {mn['step']:,} ม. · ขีดขอบแผนที่ทุก {subs[-1]:,} ม.", font=fr,
           fill=BLACK, anchor="lm")
    yy += 32
    d.rectangle((colL, yy - 13, colL + 30, yy + 13), fill=(70, 80, 60))
    _halo_text(d, (colL + 15, yy), "1", _font(17, "Bold"), _rgb(sums[0]["color"]) if sums else (255, 159, 28))
    d.text((colL + 42, yy), "หมายเลขจุดเปลี่ยนแปลง (สีตามประเภท)", font=fr, fill=BLACK, anchor="lm")
    yy += 32
    if n_sketch:
        d.line((colL, yy + 6, colL + 12, yy - 6, colL + 30, yy + 2), fill=RED, width=4, joint="curve")
        d.ellipse((colL + 24, yy - 4, colL + 34, yy + 6), fill=RED, outline=BLACK, width=1)
        d.text((colL + 42, yy), f"สิ่งที่วาดบนแผนที่ ({n_sketch} รายการ)", font=fr, fill=BLACK, anchor="lm")
        yy += 32
    if len(feats) > TAG_MAX:
        d.text((colL + 42, yy), f"(แสดงหมายเลข {TAG_MAX} จุดที่ใหญ่ที่สุด)", font=_font(17), fill=GREY,
               anchor="lm")

    # ---------------- ข้อมูลแผนที่
    info = [
        ("พิกัดกลาง", (result.get("center") or {}).get("mgrs") or to_mgrs(m.lon, m.lat)),
        ("เขตกริด", f"{gzd[:3]}  ·  จัตุรัส 100,000 ม. {', '.join(squares)}"),
        ("อ่านพิกัด", f"{ex}  =  ขวา {ex_e[:2]}.{ex_e[2:]} · ขึ้น {ex_n[:2]}.{ex_n[2:]}"),
        ("พื้นหลักฐาน", f"WGS84  ·  UTM โซน {m.epsg % 100}"),
        ("ขนาดพื้นที่", size_txt),
        ("ภาพก่อน", f"{o_side.get('label', '')} · {_src_text(o_side, maps['old']['m'])}"),
        ("ภาพหลัง", f"{n_side.get('label', '')} · {_src_text(n_side, m)}"),
        ("ทิศเหนือ", f"ทิศเหนือกริด ต่างจากทิศเหนือจริง {abs(m.convergence()):.1f}°"),
        ("ผู้จัดทำ", TEAM),
    ]
    yy = y
    vw = W - 28 - (colR + 112)
    for k, v in info:
        d.text((colR, yy), k, font=fsb, fill=GREY, anchor="lm")
        d.text((colR + 112, yy), v, font=_fit(d, v, 19, "Regular", vw), fill=BLACK, anchor="lm")
        yy += 32

    # ---------------- ท้าย
    d.rectangle((0, H - FOOT, W, H), fill=BLACK)
    d.rectangle((0, H - FOOT, W, H - FOOT + 4), fill=RED)
    d.text((W / 2, H - FOOT / 2 + 2), f"{TEAM} · S.BorderWatch", font=_font(17, "SemiBold"), fill=WHITE,
           anchor="mm")

    buf = io.BytesIO()
    page.save(buf, "JPEG", quality=JPEG_QUALITY, subsampling=0, optimize=True)
    return buf.getvalue()
