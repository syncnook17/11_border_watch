import json
import sys
from pathlib import Path

import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import change, coords, export, gis_import  # noqa: E402


def _scene(h=120, w=120, ndvi_like="forest"):
    """สร้างค่าสะท้อนแสงสังเคราะห์ตามประเภทพื้นผิว"""
    presets = {
        "forest": dict(B=0.03, G=0.06, R=0.04, N=0.40, S1=0.18),
        "bare":   dict(B=0.10, G=0.13, R=0.16, N=0.22, S1=0.30),
        "built":  dict(B=0.16, G=0.18, R=0.20, N=0.22, S1=0.30),
        "water":  dict(B=0.06, G=0.08, R=0.05, N=0.03, S1=0.01),
        "crop":   dict(B=0.05, G=0.08, R=0.07, N=0.25, S1=0.20),
        "field":  dict(B=0.08, G=0.10, R=0.12, N=0.20, S1=0.25),
    }
    p = presets[ndvi_like]
    return {k: np.full((h, w), v, np.float32) for k, v in p.items()}


def _patch(base, other, sl):
    out = {k: v.copy() for k, v in base.items()}
    for k in out:
        out[k][sl] = other[k][sl]
    return out


def test_no_change_gives_nothing():
    a = _scene()
    cls = change.classify(a, a, np.ones((120, 120), bool))
    assert cls.max() == 0


@pytest.mark.parametrize(
    "old,new,expect",
    [
        ("forest", "bare", 1),    # ถางป่า
        ("crop", "built", 2),     # สิ่งปลูกสร้าง
        ("forest", "water", 3),   # น้ำ
        ("water", "bare", 7),     # ดินงอก (น้ำหาย)
        ("crop", "field", 4),     # เกษตร (ไถ/เก็บเกี่ยว)
    ],
)
def test_classes(old, new, expect):
    base_old = _scene(ndvi_like=old)
    sl = (slice(30, 60), slice(40, 80))
    new_img = _patch(base_old, _scene(ndvi_like=new), sl)
    cls = change.classify(base_old, new_img, np.ones((120, 120), bool))
    inside = cls[sl]
    assert (inside == expect).mean() > 0.9, np.unique(inside, return_counts=True)
    assert (cls[:20, :20] == 0).all()


def test_new_road_on_bare_field_detected_by_shape():
    rng = np.random.default_rng(1)
    old = _scene(ndvi_like="field")
    for k in old:  # ให้ภาพมีความแปรปรวนเล็กน้อยเหมือนจริง
        old[k] = old[k] * (1 + 0.05 * rng.standard_normal(old[k].shape)).astype(np.float32)
    new = {k: v.copy() for k, v in old.items()}
    for k in ("B", "G", "R"):
        new[k][20:100, 58:60] *= 1.6   # ทางดินใหม่ กว้าง 20 ม. ยาว 800 ม.
    blob = {k: v.copy() for k, v in new.items()}
    for k in ("B", "G", "R"):
        blob[k] = old[k].copy()
        blob[k][40:50, 20:30] *= 1.6  # ดินไถสว่างขึ้นเป็นก้อน (ไม่ใช่ถนน)
    valid = np.ones((120, 120), bool)
    cls = change.classify(old, new, valid)
    assert (cls[20:100, 58:60] == 5).mean() > 0.7
    cls2 = change.classify(old, blob, valid)
    assert (cls2[40:50, 20:30] == 5).mean() < 0.1


def test_small_noise_removed():
    a = _scene()
    b = _patch(a, _scene(ndvi_like="bare"), (slice(10, 12), slice(10, 12)))  # 4 px = 0.25 ไร่
    cls = change.classify(a, b, np.ones((120, 120), bool), change.Params(min_area_rai=0.5))
    assert cls.max() == 0


def test_polygonize_area():
    a = _scene()
    b = _patch(a, _scene(ndvi_like="bare"), (slice(30, 60), slice(40, 80)))
    cls = change.classify(a, b, np.ones((120, 120), bool))
    tr = from_origin(450000, 1850000, 10, 10)
    feats = change.polygonize(cls, tr, "EPSG:32647")
    assert len(feats) == 1
    # 30x40 px * 100 m² = 120,000 m² = 75 ไร่
    assert abs(feats[0]["area_rai"] - 75) < 2
    assert feats[0]["center"]["mgrs"].startswith("47Q")


def test_coords_parse_roundtrip():
    lon, lat = coords.parse("16.7152, 98.5687")
    assert abs(lat - 16.7152) < 1e-6 and abs(lon - 98.5687) < 1e-6
    d = coords.describe(lon, lat)
    lon2, lat2 = coords.parse(d["mgrs"])
    assert abs(lat2 - lat) < 1e-4 and abs(lon2 - lon) < 1e-4
    zone, e, n, _ = coords.to_utm(lon, lat)
    lon3, lat3 = coords.parse(f"{zone}N {e:.0f} {n:.0f}")
    assert abs(lat3 - lat) < 1e-4 and abs(lon3 - lon) < 1e-4
    with pytest.raises(ValueError):
        coords.parse("abc")


def test_import_vector_and_raster(tmp_path):
    # GeoJSON
    gj = tmp_path / "pts.geojson"
    gj.write_text(json.dumps({"type": "FeatureCollection", "features": [
        {"type": "Feature", "properties": {"SHEET": "4842 I", "ชื่อ": "แม่สอด"},
         "geometry": {"type": "Polygon", "coordinates": [[[98.5, 16.5], [98.75, 16.5], [98.75, 16.75], [98.5, 16.75], [98.5, 16.5]]]}}]}), encoding="utf-8")
    layers = gis_import.import_file(gj, tmp_path)
    assert layers[0]["type"] == "vector" and layers[0]["label_field"] == "SHEET"
    assert layers[0]["geojson"]["features"][0]["properties"]["ชื่อ"] == "แม่สอด"

    # GeoTIFF UTM 47N
    tif = tmp_path / "l7018.tif"
    with rasterio.open(tif, "w", driver="GTiff", width=200, height=200, count=3, dtype="uint8",
                       crs="EPSG:32647", transform=from_origin(450000, 1850000, 5, 5)) as d:
        d.write(np.random.randint(0, 255, (3, 200, 200), dtype=np.uint8))
    lay = gis_import.import_file(tif, tmp_path)[0]
    assert lay["type"] == "raster"
    (s, w), (n, e) = lay["bounds"]
    assert 16 < s < n < 17 and 98 < w < e < 99

    # ภาพไม่มีพิกัด CRS แต่มี transform → ต้องถามระบบพิกัด
    tif2 = tmp_path / "nocrs.tif"
    with rasterio.open(tif2, "w", driver="GTiff", width=50, height=50, count=1, dtype="uint8",
                       transform=from_origin(450000, 1850000, 5, 5)) as d:
        d.write(np.zeros((1, 50, 50), np.uint8))
    with pytest.raises(gis_import.NeedCRS):
        gis_import.import_file(tif2, tmp_path)
    lay2 = gis_import.import_file(tif2, tmp_path, "EPSG:32647")[0]
    assert lay2["type"] == "raster"

    with pytest.raises(gis_import.ImportError_):
        gis_import.import_file(tmp_path / "x.ecw", tmp_path)


def test_export_vectors(tmp_path):
    a = _scene()
    b = _patch(a, _scene(ndvi_like="bare"), (slice(30, 60), slice(40, 80)))
    cls = change.classify(a, b, np.ones((120, 120), bool))
    feats = change.polygonize(cls, from_origin(450000, 1850000, 10, 10), "EPSG:32647")
    files = export.write_vectors(feats, tmp_path, "t")
    assert {f.suffix for f in files} == {".shp", ".kml"}
    import pyogrio.raw as raw

    meta, _, geom, fields = raw.read(str(tmp_path / "t_change.shp"))
    assert fields[2][0] == "ถางป่า / เปิดพื้นที่"
    assert "<styleUrl>#c0</styleUrl>" in (tmp_path / "t_change.kml").read_text(encoding="utf-8")
    # นำเข้ากลับได้
    back = gis_import.import_file(tmp_path / "t_change.kml", tmp_path)
    assert back[0]["count"] == 1


# ---------------------------------------------------------------- ข้อมูลมือถือ / โดรน / MGRS
def test_import_csv_gpx_photo(tmp_path):
    csvf = tmp_path / "pts.csv"
    csvf.write_text("name,lat,lon\nจุด1,16.71,98.54\nจุด2,16.72,98.55\n", encoding="utf-8")
    lay = gis_import.import_file(csvf, tmp_path)[0]
    assert lay["count"] == 2 and lay["label_field"] == "name"
    csv2 = tmp_path / "m.csv"
    csv2.write_text("ชื่อ,MGRS\nA,47Q MU 51000 45649\n", encoding="utf-8")
    lay2 = gis_import.import_file(csv2, tmp_path)[0]
    lon, lat = lay2["geojson"]["features"][0]["geometry"]["coordinates"]
    assert abs(lat - 16.6999) < 0.01 and abs(lon - 98.54) < 0.01

    gpx = tmp_path / "trk.gpx"
    gpx.write_text('<?xml version="1.0"?><gpx version="1.1" creator="t" xmlns="http://www.topografix.com/GPX/1/1">'
                   '<wpt lat="16.71" lon="98.54"><name>W1</name></wpt>'
                   '<trk><name>T</name><trkseg><trkpt lat="16.71" lon="98.54"/><trkpt lat="16.72" lon="98.55"/></trkseg></trk></gpx>')
    lays = gis_import.import_file(gpx, tmp_path)
    assert {l["name"].split(" : ")[-1] for l in lays} >= {"waypoints", "tracks"}

    from PIL import Image
    img = tmp_path / "p.jpg"
    im = Image.new("RGB", (64, 48), "red")
    ex = im.getexif()
    from PIL import ExifTags
    gps = {1: "N", 2: (16.0, 42.0, 36.0), 3: "E", 4: (98.0, 32.0, 24.0)}
    ex[ExifTags.IFD.GPSInfo] = gps
    im.save(img, exif=ex)
    layers, errors, _ = gis_import.import_many([str(img), str(csvf)], tmp_path)
    ph = [l for l in layers if l.get("kind") == "photos"][0]
    lon, lat = ph["geojson"]["features"][0]["geometry"]["coordinates"]
    assert abs(lat - 16.71) < 1e-3 and abs(lon - 98.54) < 1e-3 and not errors


def test_mgrs_grid_labels():
    from core import mgrs_grid
    g = mgrs_grid.grid(98.50, 16.68, 98.58, 16.74, zoom=13)
    assert g["step"] == 1000
    lines = [f for f in g["features"] if f["properties"]["kind"] == "E" and f["properties"]["label"] == "51"]
    lon, lat = lines[0]["geometry"]["coordinates"][3]
    assert coords.describe(lon, lat)["mgrs"].startswith("47Q MU 51000")


def test_shoreline_erosion_and_island():
    from core import shoreline
    h = w = 200
    valid = np.ones((h, w), bool)
    old = np.zeros((h, w), bool); old[:, 60:140] = True          # แม่น้ำ
    old[80:120, 90:110] = False                                    # เกาะกลางน้ำ 40x20
    new = old.copy(); new[:, 140:150] = True                       # ตลิ่งขวาถูกกัด 10 พิกเซล
    new[80:120, 90:100] = True                                     # เกาะหดลงครึ่ง
    r = shoreline.analyze(old, new, valid, from_origin(450000, 1850000, 10, 10), "EPSG:32647")
    assert r["erosion_rai"] > 0 and abs(r["erosion_rai"] - (200 * 10 + 40 * 10) * 100 / 1600) < 10
    isl = r["islands"][0]
    assert isl["status"] == "หดลง" and abs(isl["area_old_rai"] - 50) < 1 and abs(isl["area_new_rai"] - 25) < 1
    assert 80 <= r["shift"]["max_m"] <= 120


def test_phase_correlation_subpixel():
    from core import drone
    rng = np.random.default_rng(0)
    from scipy import ndimage
    a = ndimage.gaussian_filter(rng.random((256, 256)), 3)
    b = ndimage.shift(a, (-4.3, 2.6), order=3, mode="wrap")
    dy, dx, conf = drone.phase_correlation(a, b)
    assert abs(dy - 4.3) < 0.3 and abs(dx + 2.6) < 0.3 and conf > 8


def test_convert_kml_adds_mgrs(tmp_path):
    from core import convert

    kml = tmp_path / "pts.kml"
    kml.write_text("""<?xml version="1.0" encoding="UTF-8"?><kml xmlns="http://www.opengis.net/kml/2.2"><Document>
<Placemark><name>จุดตรวจ 1</name><description>ทดสอบ</description><Point><coordinates>98.5687,16.7152,0</coordinates></Point></Placemark>
<Placemark><name>เส้นทาง</name><LineString><coordinates>98.56,16.71,0 98.57,16.72,0</coordinates></LineString></Placemark>
<Placemark><name>แปลง</name><Polygon><outerBoundaryIs><LinearRing><coordinates>98.56,16.71,0 98.561,16.71,0 98.561,16.711,0 98.56,16.711,0 98.56,16.71,0</coordinates></LinearRing></outerBoundaryIs></Polygon></Placemark>
</Document></kml>""", encoding="utf-8")
    layers = gis_import.import_vector(kml)
    xml_all, total = "", 0
    for lay in layers:
        xml, n = convert.vector_folder(lay, "#ff0000")
        xml_all += xml
        total += n
    assert total == 3
    m = coords.to_mgrs(98.5687, 16.7152, 5)
    assert f"จุดตรวจ 1 | {m}" in xml_all
    assert "MGRS จุดเริ่ม" in xml_all and "ความยาว" in xml_all and "ไร่" in xml_all
    out = convert.write_kml(tmp_path / "o.kml", "t", [xml_all], convert.layer_bounds(layers))
    import xml.etree.ElementTree as ET
    ET.parse(out["path"])  # KML ต้องถูกต้องตามรูปแบบ XML


def test_convert_raster_kmz_keeps_white_map(tmp_path):
    import zipfile

    from PIL import Image
    from core import kmz

    # แผนที่สแกนพื้นขาว มีขอบดำรอบนอก และตัวอักษรดำตรงกลาง
    h = w = 400
    a = np.full((3, h, w), 255, np.uint8)
    a[:, :20, :] = 0; a[:, -20:, :] = 0; a[:, :, :20] = 0; a[:, :, -20:] = 0
    a[:, 190:210, 100:300] = 0
    p = tmp_path / "map.tif"
    with rasterio.open(p, "w", driver="GTiff", width=w, height=h, count=3, dtype="uint8", crs="EPSG:32647",
                       transform=from_origin(450000, 1850000, 2, 2)) as d:
        d.write(a)
    out = tmp_path / "m.kmz"
    res = kmz.build(out, "ทดสอบ", [{"name": "map", "path": str(p)}], [], budget_mb=5,
                    bounds4326=(98.53, 16.72, 98.54, 16.73))
    assert out.exists() and res["size_mb"] <= 5
    with zipfile.ZipFile(out) as z:
        names = z.namelist()
        assert "doc.kml" in names and any(n.startswith("r0/") for n in names)
        png = [n for n in names if n.lower().endswith(".png")]
        if png:  # ภาพที่มีส่วนโปร่งใสเก็บเป็น PNG
            import io
            im = Image.open(io.BytesIO(z.read(sorted(png, key=len)[0]))).convert("RGBA")
            al = np.array(im)[..., 3]
            cy, cx = al.shape[0] // 2, al.shape[1] // 4
            assert al[cy // 2, cx] > 0  # พื้นขาวในแผนที่ไม่โปร่งใส
            assert al[0, 0] == 0        # ขอบดำนอกภาพโปร่งใส


def test_kmz_mobile_uses_ground_overlays(tmp_path):
    """แอป Google Earth มือถือไม่แสดง SuperOverlay → โหมด mobile ต้องเป็น GroundOverlay ใน doc.kml โดยตรง"""
    import re
    import xml.etree.ElementTree as ET
    import zipfile

    from core import kmz

    h, w = 2500, 2300  # ใหญ่กว่า 1 แผ่น (1024) → หลายแผ่น
    a = np.random.default_rng(1).integers(0, 255, (3, h, w), dtype=np.uint8)
    p = tmp_path / "o.tif"
    with rasterio.open(p, "w", driver="GTiff", width=w, height=h, count=3, dtype="uint8", crs="EPSG:32647",
                       transform=from_origin(452000, 1849000, 0.5, 0.5)) as d:
        d.write(a)
    out = tmp_path / "m.kmz"
    kmz.build(out, "t", [{"name": "o", "path": str(p)}], [], budget_mb=None, mode="mobile")
    with zipfile.ZipFile(out) as z:
        doc = z.read("doc.kml").decode("utf-8")
        ET.fromstring(doc)
        assert "<NetworkLink" not in doc and "<Region" not in doc
        hrefs = re.findall(r"<href>([^<]+)</href>", doc)
        overlays = [x for x in hrefs if x.startswith("r0/t/")]
        assert len(overlays) >= 2
        names = set(z.namelist())
        assert all(x in names for x in overlays)


def test_sketch_folder_mixed_types():
    """สิ่งที่วาด: จุด + เส้น + รูปปิด อยู่ในไฟล์เดียว แยกโฟลเดอร์ตามชนิด สีแยกรายการ"""
    import xml.etree.ElementTree as ET

    from core import convert

    fc = {"type": "FeatureCollection", "features": [
        {"type": "Feature", "geometry": {"type": "Point", "coordinates": [98.5687, 16.7152]},
         "properties": {"name": "ป้อม", "description": "ทดสอบ\nบรรทัด 2", "color": "#123456"}},
        {"type": "Feature", "geometry": {"type": "LineString", "coordinates": [[98.56, 16.71], [98.57, 16.72]]},
         "properties": {"name": "เส้นทาง", "color": "#abcdef"}},
        {"type": "Feature", "geometry": {"type": "Polygon", "coordinates": [[[98.56, 16.71], [98.561, 16.71],
                                                                             [98.561, 16.711], [98.56, 16.71]]]},
         "properties": {"name": "แปลง"}},
    ]}
    xml, n = convert.sketch_folder(fc)
    assert n == 3
    ET.fromstring(f'<kml xmlns="http://www.opengis.net/kml/2.2">{xml}</kml>')
    for s in ("จุด (1)", "เส้น (1)", "พื้นที่ (1)", "ff563412", "ffefcdab", "บรรทัด 2", "ป้อม | 47Q"):
        assert s in xml, s
    # แอปมือถือวาดเส้น/พื้นที่ที่ติดพื้นไว้ใต้ภาพ GroundOverlay → ต้องลอยเหนือพื้น
    assert xml.count("<altitudeMode>relativeToGround</altitudeMode>") >= 2
    assert "<tessellate>" not in xml


def _dsm(path, arr, x0=500000.0, y0=1500000.0, res=0.1):
    with rasterio.open(path, "w", driver="GTiff", width=arr.shape[1], height=arr.shape[0], count=1, dtype="float32",
                       crs="EPSG:32647", transform=from_origin(x0, y0, res, res)) as d:
        d.write(arr.astype(np.float32), 1)


def test_dsm_diff_ignores_edge_misalignment(tmp_path):
    """อาคารเดิมเหลื่อม 5 ซม. ต้องไม่กลายเป็นความสูงเปลี่ยน · อาคารใหม่ / รื้อถอน ต้องเห็น"""
    from shapely.geometry import box, mapping
    from pyproj import Transformer

    from core import drone

    h = w = 600
    old = np.full((h, w), 20.0)
    old[100:250, 100:250] = 28.0          # อาคารเดิม (คงอยู่)
    old[400:500, 400:500] = 26.0          # อาคารที่จะถูกรื้อ
    new = np.full((h, w), 20.0)
    new[100:250, 100:250] = 28.0
    new[300:350, 100:200] = 25.0          # อาคารใหม่
    _dsm(tmp_path / "o.tif", old)
    _dsm(tmp_path / "n.tif", new, x0=500000.05)  # เหลื่อม 5 ซม.
    tr = Transformer.from_crs(32647, 4326, always_xy=True)
    w0, s0 = tr.transform(500000 + 1, 1500000 - 59)
    e0, n0 = tr.transform(500000 + 59, 1500000 - 1)
    g = drone.make_grid(mapping(box(w0, s0, e0, n0)), 0.1)
    dz = drone.dsm_diff(str(tmp_path / "o.tif"), str(tmp_path / "n.tif"), g)
    big = np.abs(dz) > 2
    assert big.sum() > 0
    # ขอบอาคารเดิมไม่มีค่าเปลี่ยนเกิน 2 ม. (ยกเว้นบริเวณอาคารใหม่/รื้อ)
    from scipy import ndimage
    lab, n = ndimage.label(big)
    sizes = ndimage.sum(big, lab, range(1, n + 1))
    assert n <= 3 and sizes.min() > 1000, (n, sizes)


def test_clean_keeps_mixed_change_group():
    """ชิ้นเล็กต่างประเภทที่ติดกัน (รื้ออาคาร + ตัดต้นไม้) ต้องไม่ถูกลบทิ้งเพราะแต่ละชิ้นเล็กกว่าเกณฑ์"""
    from core import change

    cls = np.zeros((100, 100), np.uint8)
    cls[20:40, 20:40] = 8   # 400 px
    cls[20:40, 40:60] = 1   # 400 px ติดกัน
    cls[80:83, 80:83] = 2   # จุดรบกวนเดี่ยว 9 px
    p = change.Params(min_area_rai=600 * 1.0 / 1600)  # เกณฑ์ 600 px ที่ 1 ม./px
    out = change.clean(cls, p, res=1.0)
    assert (out == 8).sum() > 300 and (out == 1).sum() > 300
    assert (out == 2).sum() == 0


def test_gdal_cache_not_tiny_after_tiles(tmp_path):
    """rasterio.Env(GDAL_CACHEMAX=<int>) มีหน่วยเป็นไบต์ — ตั้ง 256 = แคช 256 ไบต์ ทำให้อ่านภาพช้าลง ~300 เท่าทั้งโปรแกรม"""
    import threading

    from rasterio._env import get_gdal_config

    from core import render, stac

    p = tmp_path / "t.tif"
    with rasterio.open(p, "w", driver="GTiff", width=256, height=256, count=3, dtype="uint8", crs="EPSG:3857",
                       transform=from_origin(0, 0, 1, 1)) as d:
        d.write(np.zeros((3, 256, 256), np.uint8))
    th = threading.Thread(target=lambda: render._dataset(str(p)))
    th.start()
    th.join()
    assert int(get_gdal_config("GDAL_CACHEMAX")) >= 64 * 1024 * 1024
    assert stac.GDAL_ENV["GDAL_CACHEMAX"] >= 64 * 1024 * 1024


def test_elongated_rejects_wide_field_strip():
    """ถนน/ทาง = ยาวและแคบจริง · แปลงเกษตรยาว 400 ม. กว้าง 60 ม. ไม่ใช่ทาง"""
    from core import change

    road = np.zeros((100, 100), bool)
    road[50:52, 5:95] = True
    strip = np.zeros((100, 100), bool)
    strip[20:26, 5:45] = True
    assert change.elongated(road).sum() > 0
    assert change.elongated(strip).sum() == 0
