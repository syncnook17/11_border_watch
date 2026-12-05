"""เตรียมสภาพแวดล้อมของโปรแกรมให้ทำงานได้เหมือนกันทุกเครื่อง

ต้องเรียก prepare() ก่อน import rasterio / pyogrio / pyproj (core/__init__.py เรียกให้แล้ว)

ปัญหาที่แก้:
1. เครื่องที่ติดตั้ง QGIS / ArcGIS / OSGeo4W จะตั้งตัวแปรระบบ PROJ_LIB, GDAL_DATA, GDAL_DRIVER_PATH ฯลฯ
   rasterio จะไปใช้ฐานข้อมูลพิกัด (proj.db) ของโปรแกรมอื่นแทนของตัวเอง
   → "The EPSG code is unknown ... proj.db" เปิดภาพโดรน/ตัดภาพดาวเทียม/ประมวลผลไม่ได้
2. เครือข่ายหน่วยงานที่มีไฟร์วอลล์ตรวจ SSL หรือมี proxy:
   requests และ GDAL ใช้รายการใบรับรองของ certifi ไม่ใช่ของ Windows → ค้นภาพ/โหลดภาพดาวเทียมไม่ได้
   แก้โดยรวมใบรับรองของ Windows เข้ากับ certifi และส่งค่า proxy ของ Windows ให้ GDAL
"""
from __future__ import annotations

import os
import ssl
import sys
import urllib.request
from pathlib import Path

REPORT: list[str] = []   # บันทึกว่าแก้อะไรไปบ้าง (แสดงใน log และ selftest)
_DONE = False

# ตัวแปรที่โปรแกรม GIS อื่นตั้งไว้ แล้วทำให้ไลบรารีที่ฝังมาในโปรแกรมทำงานผิด
_FOREIGN_PREFIXES = ("GDAL_", "PROJ_", "CPL_", "OGR_")
_FOREIGN_EXACT = ("PROJ_LIB", "PROJ_DATA", "GDAL_DATA", "GDAL_DRIVER_PATH", "CURL_CA_BUNDLE",
                  "REQUESTS_CA_BUNDLE", "SSL_CERT_FILE", "SSL_CERT_DIR")


def _app_data_dir() -> Path:
    import tempfile

    d = Path(os.environ.get("LOCALAPPDATA") or tempfile.gettempdir()) / "BorderWatch"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _clean_foreign_env() -> None:
    removed = []
    for k in list(os.environ):
        ku = k.upper()
        if ku.startswith(_FOREIGN_PREFIXES) or ku in _FOREIGN_EXACT:
            removed.append(f"{k}={os.environ[k]}")
            del os.environ[k]
    if removed:
        REPORT.append("ล้างค่าที่โปรแกรมอื่นตั้งไว้: " + "; ".join(removed))


def _ca_bundle() -> str | None:
    """certifi + ใบรับรองใน Windows (ROOT, CA) → ไฟล์ .pem ไฟล์เดียว"""
    parts: list[str] = []
    try:
        import certifi

        parts.append(Path(certifi.where()).read_text(encoding="ascii", errors="ignore"))
    except Exception:  # noqa: BLE001
        pass
    n_win = 0
    if sys.platform == "win32":
        seen = set()
        for store in ("ROOT", "CA"):
            try:
                certs = ssl.enum_certificates(store)
            except Exception:  # noqa: BLE001
                continue
            for der, enc, _trust in certs:
                if enc != "x509_asn" or der in seen:
                    continue
                seen.add(der)
                try:
                    parts.append(ssl.DER_cert_to_PEM_cert(der))
                    n_win += 1
                except Exception:  # noqa: BLE001
                    continue
    if not parts:
        return None
    p = _app_data_dir() / "cacert.pem"
    try:
        p.write_text("\n".join(parts), encoding="ascii", errors="ignore")
    except OSError:
        return None
    REPORT.append(f"ใบรับรอง SSL: certifi + Windows {n_win} รายการ")
    return str(p)


def _proxy() -> None:
    """ส่ง proxy ที่ตั้งไว้ใน Windows ให้ GDAL (requests อ่านเองได้อยู่แล้ว)"""
    try:
        px = urllib.request.getproxies()
    except Exception:  # noqa: BLE001
        px = {}
    url = px.get("https") or px.get("http")
    # เรียกหา server ในเครื่องเองต้องไม่ผ่าน proxy
    no = os.environ.get("NO_PROXY", "")
    os.environ["NO_PROXY"] = ",".join(x for x in (no, "127.0.0.1", "localhost") if x)
    if not url:
        return
    hostport = url.split("://", 1)[-1].rstrip("/")
    os.environ["GDAL_HTTP_PROXY"] = hostport
    REPORT.append(f"ใช้ proxy ของ Windows: {hostport}")


def prepare() -> None:
    global _DONE
    if _DONE:
        return
    _DONE = True
    _clean_foreign_env()
    ca = _ca_bundle()
    if ca:
        for k in ("GDAL_CURL_CA_BUNDLE", "PROJ_CURL_CA_BUNDLE", "CURL_CA_BUNDLE", "REQUESTS_CA_BUNDLE", "SSL_CERT_FILE"):
            os.environ[k] = ca
    _proxy()
    for line in REPORT:
        try:
            print("[sysenv]", line)
        except (UnicodeError, OSError, ValueError):   # console ที่พิมพ์ภาษาไทยไม่ได้ ห้ามทำให้โปรแกรมล้ม
            pass
