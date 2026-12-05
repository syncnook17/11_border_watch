"""เลือก GPU สำหรับ AI (ONNX Runtime + DirectML)

DirectML เป็นช่องทางของ Windows ที่สั่งงาน GPU ผ่านไดรเวอร์ของผู้ผลิต (NVIDIA/AMD/Intel)
จึงใช้ RTX ได้เต็มที่โดยไม่ต้องติดตั้ง CUDA แยก
โน้ตบุ๊กที่มี GPU 2 ตัว (Intel ในตัว + การ์ดแยก) ต้องขอ "high_performance" ไม่เช่นนั้นอาจได้ GPU ในตัวที่ช้ากว่าหลายสิบเท่า
"""
from __future__ import annotations

import functools
import subprocess

DML_OPTIONS = {"performance_preference": "high_performance", "device_filter": "gpu"}


def providers(use_dml: bool = True) -> list:
    if use_dml:
        return [("DmlExecutionProvider", DML_OPTIONS), "CPUExecutionProvider"]
    return ["CPUExecutionProvider"]


@functools.lru_cache(maxsize=1)
def gpu_name() -> str:
    """ชื่อการ์ดจอที่แรงที่สุดในเครื่อง (ใช้แสดงผล)"""
    try:
        out = subprocess.run(
            ["powershell", "-NoProfile", "-Command",
             "(Get-CimInstance Win32_VideoController | Select-Object -ExpandProperty Name) -join '|'"],
            capture_output=True, text=True, timeout=8, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        ).stdout.strip()
    except Exception:  # noqa: BLE001
        return "GPU"
    names = [n.strip() for n in out.split("|") if n.strip()]
    for key in ("NVIDIA", "Radeon", "AMD", "Arc"):
        for n in names:
            if key.lower() in n.lower():
                return n
    return names[0] if names else "GPU"
