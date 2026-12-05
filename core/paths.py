"""ตำแหน่งไฟล์ของโปรแกรม (รองรับทั้งตอนรันจาก source และตอนเป็น .exe)"""
from __future__ import annotations

import os
import shutil
import sys
import tempfile
from pathlib import Path

FROZEN = getattr(sys, "frozen", False)

# โฟลเดอร์ทรัพยากร (web/, models/, fonts/)
if FROZEN:
    RES_DIR = Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent))
    APP_DIR = Path(sys.executable).parent
else:
    RES_DIR = Path(__file__).resolve().parent.parent
    APP_DIR = RES_DIR

WEB_DIR = RES_DIR / "web"
MODEL_DIR = RES_DIR / "models"
FONT_DIR = RES_DIR / "web" / "vendor" / "fonts"


def _pick_work_dir() -> Path:
    base = Path(os.environ.get("LOCALAPPDATA", tempfile.gettempdir())) / "BorderWatch" / "work"
    return base


WORK_DIR = _pick_work_dir()


def reset_work_dir() -> None:
    """ไม่เก็บประวัติ: ล้างไฟล์งานเก่าทุกครั้งที่เปิดโปรแกรม"""
    if WORK_DIR.exists():
        shutil.rmtree(WORK_DIR, ignore_errors=True)
    WORK_DIR.mkdir(parents=True, exist_ok=True)


def font_path(bold: bool = False) -> Path:
    return FONT_DIR / ("Sarabun-Bold.ttf" if bold else "Sarabun-Regular.ttf")
