"""โหมดนักพัฒนา: รัน BorderWatch ในเบราว์เซอร์ และรีสตาร์ต server เองเมื่อแก้ไฟล์ .py

ไม่ใช้ `uvicorn --reload` เพราะบน Windows process เก่ามักค้างถือพอร์ตไว้และยังตอบด้วยโค้ดเก่า
ตัวนี้จะปิด process ทั้งชุด (taskkill /T) แล้วเปิดใหม่ทุกครั้งที่ core/ หรือ server/ เปลี่ยน

ใช้: .venv\\Scripts\\python tools\\dev_server.py [พอร์ต]   (หรือดับเบิลคลิก dev.bat)
"""
from __future__ import annotations

import socket
import subprocess
import sys
import time
import webbrowser
from pathlib import Path

for _s in (sys.stdout, sys.stderr):  # ข้อความภาษาไทย: กันล้มเมื่อ console ไม่ใช่ UTF-8
    if _s is not None:
        _s.reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(__file__).resolve().parent.parent
_ARGS = [a for a in sys.argv[1:] if not a.startswith("--")]
PORT = int(_ARGS[0]) if _ARGS else 8000
OPEN_BROWSER = "--no-browser" not in sys.argv
WATCH = ("core", "server")


def snapshot() -> dict:
    return {p: p.stat().st_mtime for d in WATCH for p in (ROOT / d).rglob("*.py")}


def port_busy() -> bool:
    with socket.socket() as s:
        s.settimeout(0.3)
        return s.connect_ex(("127.0.0.1", PORT)) == 0


def start() -> subprocess.Popen:
    if port_busy():
        print(f"!! พอร์ต {PORT} ถูกใช้อยู่ (อาจมี server เก่าค้าง) — ปิดหน้าต่าง dev.bat เก่า หรือระบุพอร์ตอื่น เช่น dev.bat 8010")
        sys.exit(1)
    return subprocess.Popen([sys.executable, "-m", "uvicorn", "server.api:app", "--host", "127.0.0.1",
                             "--port", str(PORT), "--log-level", "warning"], cwd=ROOT)


def stop(p: subprocess.Popen) -> None:
    if p.poll() is None:
        subprocess.run(["taskkill", "/PID", str(p.pid), "/T", "/F"], capture_output=True)
        try:
            p.wait(10)
        except subprocess.TimeoutExpired:
            pass
    for _ in range(50):  # รอให้พอร์ตว่างจริง
        if not port_busy():
            return
        time.sleep(0.1)


def wait_ready(p: subprocess.Popen, timeout: float = 30) -> bool:
    t0 = time.time()
    while time.time() - t0 < timeout:
        if p.poll() is not None:
            return False
        if port_busy():
            return True
        time.sleep(0.2)
    return False


def main() -> None:
    url = f"http://127.0.0.1:{PORT}/"
    snap = snapshot()
    p = start()
    try:
        if wait_ready(p):
            print(f"BorderWatch (โหมดพัฒนา) พร้อมที่ {url}")
            print("แก้ core/ หรือ server/ → รีสตาร์ตเอง (ต้องเพิ่มไฟล์ใหม่) · แก้ web/ → กด Ctrl+F5 · ปิด: Ctrl+C")
            if OPEN_BROWSER:
                webbrowser.open(url)
        else:
            print("!! เปิด server ไม่สำเร็จ ดูข้อความผิดพลาดด้านบน (แก้โค้ดแล้วจะลองใหม่เอง)")
        while True:
            time.sleep(1)
            cur = snapshot()
            if cur == snap:
                continue
            time.sleep(0.5)  # รอให้บันทึกไฟล์ครบ
            old, snap = snap, snapshot()
            changed = sorted(str(k.relative_to(ROOT)) for k in set(old) | set(snap) if old.get(k) != snap.get(k))
            print(f"\n[{time.strftime('%H:%M:%S')}] มีการแก้โค้ด {', '.join(changed[:4])} → รีสตาร์ต server")
            stop(p)
            p = start()
            print("   พร้อมแล้ว (ในเบราว์เซอร์กด F5 แล้วเพิ่มไฟล์ใหม่)" if wait_ready(p)
                  else "   !! server เปิดไม่ขึ้น (โค้ดอาจมีข้อผิดพลาด ดูด้านบน) — แก้แล้วบันทึกอีกครั้ง")
    except KeyboardInterrupt:
        print("\nปิด server")
    finally:
        stop(p)


if __name__ == "__main__":
    main()
