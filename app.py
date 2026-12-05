"""S.BorderWatch: โปรแกรมติดตามการเปลี่ยนแปลงพื้นที่ชายแดนจากภาพดาวเทียม

เปิดเป็นหน้าต่างโปรแกรม (ไม่ต้องใช้ browser) ด้วย pywebview + Edge WebView2
"""
from __future__ import annotations

import ctypes
import os
import socket
import sys
import threading
import time
import urllib.request


def _setup_log():
    """โหมดหน้าต่าง (.exe) ไม่มี console → เขียน log ลงไฟล์ไว้ตรวจปัญหา"""
    if sys.stdout is None or sys.stderr is None or getattr(sys, "frozen", False):
        import faulthandler

        d = os.path.join(os.environ.get("LOCALAPPDATA", "."), "BorderWatch")
        os.makedirs(d, exist_ok=True)
        f = open(os.path.join(d, "borderwatch.log"), "w", encoding="utf-8", buffering=1)  # noqa: SIM115
        sys.stdout = f
        sys.stderr = f
        faulthandler.enable(f)


_setup_log()


def _msgbox(text: str, title: str = "S.BorderWatch") -> None:
    ctypes.windll.user32.MessageBoxW(0, text, title, 0x10)


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


class JsApi:
    """ฟังก์ชันที่หน้าจอเรียกใช้ได้ (หน้าต่างเลือกไฟล์/โฟลเดอร์ของ Windows)"""

    def __init__(self):
        self._window = None

    def open_files(self):
        import webview

        # หมายเหตุ: pywebview ตรวจชื่อด้วย regex [\w ]+ ซึ่งไม่รับสระ/วรรณยุกต์ไทย → ต้องเป็นภาษาอังกฤษ
        types = (
            "GIS files (*.tif;*.tiff;*.jp2;*.jpg;*.jpeg;*.png;*.img;*.shp;*.geojson;*.json;*.kml;*.kmz;*.gpkg;*.gpx;*.csv;*.zip;*.ecw;*.sid)",
            "All files (*.*)",
        )
        res = self._window.create_file_dialog(webview.FileDialog.OPEN, allow_multiple=True, file_types=types)
        return list(res) if res else []

    def choose_folder(self):
        import webview

        res = self._window.create_file_dialog(webview.FileDialog.FOLDER)
        if not res:
            return None
        return res[0] if isinstance(res, (list, tuple)) else res


def selftest() -> int:
    """ตรวจสอบระบบโดยไม่เปิดหน้าต่าง: S.BorderWatch.exe --selftest → เขียนผลลง selftest.txt"""
    import tempfile
    import traceback
    from pathlib import Path

    from core.paths import APP_DIR, reset_work_dir

    lines, ok_all = [], True

    def check(name, fn):
        nonlocal ok_all
        t = time.time()
        try:
            r = fn()
            lines.append(f"[ OK ] {name}: {r} ({time.time() - t:.1f}s)")
        except Exception as e:  # noqa: BLE001
            ok_all = False
            lines.append(f"[FAIL] {name}: {e}\n{traceback.format_exc()[-800:]}")

    reset_work_dir()

    def t_sr():
        import numpy as np
        from rasterio.transform import from_origin

        from core import sr

        b = {k: np.full((100, 100), 0.1, np.float32) for k in "RGBN"}
        out = Path(tempfile.gettempdir()) / "bw_selftest_sr.tif"
        r = sr.super_resolve(b, np.ones((100, 100), bool), from_origin(450000, 1850000, 10, 10), "EPSG:32647", out)
        return r["device"]

    def t_tile():
        from server.api import LAYERS  # noqa: F401
        from core import render
        import rasterio
        from rasterio.transform import from_origin
        import numpy as np

        p = Path(tempfile.gettempdir()) / "bw_selftest_rgb.tif"
        with rasterio.open(p, "w", driver="GTiff", width=256, height=256, count=3, dtype="uint8",
                           crs="EPSG:32647", transform=from_origin(450000, 1850000, 10, 10)) as d:
            d.write(np.full((3, 256, 256), 128, np.uint8))
        return f"{len(render.tile_png(str(p), 14, 12676, 7419, {'indexes': (1, 2, 3)}))} bytes"

    def t_vec():
        import pyogrio

        d = pyogrio.list_drivers()
        return f"KML={d.get('KML')} SHP={d.get('ESRI Shapefile')} GPKG={d.get('GPKG')}"

    def t_coords():
        from core import coords

        return coords.describe(98.54, 16.71)["mgrs"]

    def t_net():
        from core import stac

        aoi = {"type": "Polygon", "coordinates": [[[98.52, 16.69], [98.53, 16.69], [98.53, 16.70], [98.52, 16.70], [98.52, 16.69]]]}
        s = stac.search_scenes(aoi, "2025-01-01/2025-01-31", "S2")
        if not s:
            return "พบภาพ 0 วัน"
        import rasterio

        it = s[0].items[0]
        href = next(a.href for a in it.assets.values() if ".tif" in a.href.lower())
        with rasterio.Env(**stac.GDAL_ENV), rasterio.open(href) as ds:
            w = ds.width
        return f"พบภาพ {len(s)} วัน · ดาวน์โหลดภาพได้ ({w} px)"

    def t_env():
        from core import sysenv

        return " | ".join(sysenv.REPORT) or "ไม่มีค่าจากโปรแกรมอื่นรบกวน"

    def t_webview2():
        import winreg

        keys = [
            (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"),
            (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"),
            (winreg.HKEY_CURRENT_USER, r"Software\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"),
        ]
        for root, k in keys:
            try:
                with winreg.OpenKey(root, k) as h:
                    return "WebView2 " + winreg.QueryValueEx(h, "pv")[0]
            except OSError:
                continue
        raise RuntimeError("ไม่พบ WebView2 Runtime")

    def t_webview_import():
        import webview  # noqa: F401
        import webview.platforms.edgechromium  # noqa: F401

        return "ok"

    def t_geoai():
        import numpy as np

        from core import detect

        rgb = np.full((3, 600, 600), 120, np.uint8)
        valid = np.ones((600, 600), bool)
        detect.building_prob(rgb, valid)
        from rasterio.transform import from_origin

        detect.objects(np.full((3, 1024, 1024), 120, np.uint8), np.ones((1024, 1024), bool), from_origin(0, 0, 0.15, 0.15))
        return f"อาคาร + ยานพาหนะ/เรือ ({detect.device_name()})"

    def t_kmz():
        from core import kmz, mgrs_grid  # noqa: F401  (ตรวจว่าโหลดโมดูล kmz ได้)

        g = mgrs_grid.grid(98.5, 16.68, 98.58, 16.74, zoom=13)
        return f"KMLSUPEROVERLAY พร้อม · กริด MGRS {len(g['features'])} เส้น"

    def t_convert():
        import zipfile

        import numpy as np
        import rasterio
        from rasterio.transform import from_origin

        from core import convert, gis_import, kmz

        d = Path(tempfile.mkdtemp(prefix="bwst_"))
        k = d / "t.kml"
        k.write_text('<?xml version="1.0" encoding="UTF-8"?><kml xmlns="http://www.opengis.net/kml/2.2"><Document>'
                     '<Placemark><name>A</name><Point><coordinates>98.5687,16.7152,0</coordinates></Point></Placemark>'
                     '</Document></kml>', encoding="utf-8")
        lay = gis_import.import_vector(k)[0]
        xml, n = convert.vector_folder(lay, "#ff0000")
        assert n == 1 and "47Q MU" in xml
        t = d / "t.tif"
        with rasterio.open(t, "w", driver="GTiff", width=300, height=300, count=3, dtype="uint8", crs="EPSG:32647",
                           transform=from_origin(452000, 1849000, 1, 1)) as ds:
            ds.write(np.full((3, 300, 300), 200, np.uint8))
        res = kmz.build(d / "t.kmz", "t", [{"name": "t", "path": str(t)}], [xml], budget_mb=5,
                        bounds4326=convert.layer_bounds([lay]))
        with zipfile.ZipFile(d / "t.kmz") as z:
            assert "doc.kml" in z.namelist()
        return f"KML → MGRS + ภาพ → KMZ ({res['size_mb']} MB)"

    check("สภาพแวดล้อมเครื่อง", t_env)
    check("AI super-resolution", t_sr)
    check("แปลงไฟล์ (KML/ภาพ → KMZ + MGRS)", t_convert)
    check("GeoAI (อาคาร/ยานพาหนะ/เรือ)", t_geoai)
    check("KMZ / กริด MGRS", t_kmz)
    check("Tile server (rio-tiler)", t_tile)
    check("Vector drivers", t_vec)
    check("พิกัด MGRS", t_coords)
    check("อินเทอร์เน็ต / ค้นและดาวน์โหลดภาพดาวเทียม", t_net)
    check("WebView2", t_webview2)
    check("pywebview", t_webview_import)
    lines.append("ผลรวม: " + ("ผ่านทั้งหมด" if ok_all else "มีรายการไม่ผ่าน"))
    out = APP_DIR / "selftest.txt"
    try:
        out.write_text("\n".join(lines), encoding="utf-8")
    except OSError:
        out = Path(tempfile.gettempdir()) / "borderwatch_selftest.txt"
        out.write_text("\n".join(lines), encoding="utf-8")
    print("\n".join(lines))
    return 0 if ok_all else 1


def main():
    if "--selftest" in sys.argv:
        sys.exit(selftest())
    # ทำให้ตัวอักษรคมชัดบนจอ DPI สูง
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:  # noqa: BLE001
        pass

    from core.paths import reset_work_dir

    reset_work_dir()

    import uvicorn

    from server.api import app

    port = _free_port()
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", access_log=False)
    server = uvicorn.Server(config)
    t = threading.Thread(target=server.run, daemon=True)
    t.start()
    url = f"http://127.0.0.1:{port}/"
    for _ in range(200):
        try:
            urllib.request.urlopen(url + "api/info", timeout=1)
            break
        except Exception:  # noqa: BLE001
            time.sleep(0.05)

    if "--browser" in sys.argv:  # สำหรับนักพัฒนา: เปิดใน browser
        import webbrowser

        webbrowser.open(url)
        t.join()
        return

    import webview

    api = JsApi()
    win = webview.create_window(
        "S.BorderWatch – ติดตามการเปลี่ยนแปลงพื้นที่ชายแดน · RAVEN UAV TEAM กองกำลังสุรศักดิ์มนตรี",
        url,
        js_api=api,
        width=1366,
        height=860,
        min_size=(1024, 680),
        maximized=True,
        text_select=True,
    )
    api._window = win
    try:
        webview.start(gui="edgechromium", private_mode=False, storage_path=os.path.join(
            os.environ.get("LOCALAPPDATA", "."), "BorderWatch", "webview"))
    except Exception as e:  # noqa: BLE001
        _msgbox(
            "เปิดหน้าต่างโปรแกรมไม่ได้ เครื่องนี้อาจยังไม่มี Microsoft Edge WebView2 Runtime\n\n"
            "กรุณาติดตั้งจาก https://go.microsoft.com/fwlink/p/?LinkId=2124703\n\n"
            f"รายละเอียด: {e}"
        )
    server.should_exit = True


if __name__ == "__main__":
    try:
        main()
    except Exception as e:  # noqa: BLE001
        import traceback

        _msgbox(f"เกิดข้อผิดพลาด:\n{e}\n\n{traceback.format_exc()[-1500:]}")
