"""บีบอัดโฟลเดอร์โปรแกรมเป็น zip สำหรับแจก

ใช้แทน Compress-Archive ของ PowerShell ซึ่งล้มทันทีเมื่อแอนติไวรัสกำลังสแกนไฟล์ที่เพิ่ง build
ตัวนี้จะรอแล้วลองใหม่ (ไฟล์ละไม่เกิน 30 วินาที)

ใช้: python tools/make_zip.py <โฟลเดอร์ต้นทาง> <ไฟล์ zip ปลายทาง>
"""
from __future__ import annotations

import os
import sys
import time
import zipfile


def main(src: str, out: str) -> None:
    base = os.path.dirname(os.path.abspath(src))
    n = 0
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as z:
        for root, _, files in os.walk(src):
            for f in files:
                p = os.path.join(root, f)
                arc = os.path.relpath(p, base)
                for _ in range(30):
                    try:
                        z.write(p, arc)
                        n += 1
                        break
                    except PermissionError:
                        time.sleep(1)
                else:
                    raise SystemExit(f"ไฟล์ถูกล็อกนานเกินไป: {p}")
    print(f"{n} ไฟล์ → {out} ({os.path.getsize(out) // (1024 * 1024)} MB)")


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
