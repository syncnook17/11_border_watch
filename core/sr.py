"""AI Super-resolution (SEN2SR-Lite, 10 ม. → 2.5 ม.) ผ่าน ONNX Runtime

- ใช้ GPU ได้ทุกยี่ห้อผ่าน DirectML ถ้าไม่มี/ใช้ไม่ได้ → CPU อัตโนมัติ
- ประมวลผลทีละชิ้น (tile) แล้วเขียนลงไฟล์ทันที เพื่อไม่ให้กินหน่วยความจำ
- ภาพจาก AI ใช้ "ดูด้วยตา" เท่านั้น ไม่ใช่หลักฐาน
"""
from __future__ import annotations

import threading
from pathlib import Path
from typing import Callable

import numpy as np
import rasterio
from rasterio.transform import Affine
from rasterio.windows import Window

from . import gpu
from .paths import MODEL_DIR

SCALE = 4
TILE = 128
PAD = 16
ORDER = ("R", "G", "B", "N")  # ลำดับแบนด์ที่โมเดลต้องการ: B04, B03, B02, B08

_lock = threading.Lock()
_session = None
_device = "ไม่มีโมเดล"


def model_path() -> Path:
    return MODEL_DIR / "sen2sr_lite_rgbn_x4.onnx"


def _get_session():
    global _session, _device
    with _lock:
        if _session is not None:
            return _session
        p = model_path()
        if not p.exists():
            return None
        import onnxruntime as ort

        avail = ort.get_available_providers()
        tries = []
        if "DmlExecutionProvider" in avail:
            tries.append(gpu.providers(True))
        tries.append(["CPUExecutionProvider"])
        for prov in tries:
            try:
                so = ort.SessionOptions()
                so.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
                # ไม่ให้ thread ของ ONNX หมุนรอ (แย่ CPU กับ FFT)
                so.add_session_config_entry("session.intra_op.allow_spinning", "0")
                so.add_session_config_entry("session.inter_op.allow_spinning", "0")
                if prov[0] != "CPUExecutionProvider":
                    so.enable_mem_pattern = False
                    so.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
                sess = ort.InferenceSession(str(p), so, providers=prov)
                # ทดสอบรันจริง 1 ครั้ง (บางเครื่อง DirectML สร้างได้แต่รันไม่ได้)
                x = np.full((1, 4, TILE, TILE), 0.1, np.float32)
                sess.run(None, {sess.get_inputs()[0].name: x})
                _get_lowpass()
                _session = sess
                _device = f"GPU {gpu.gpu_name()}" if sess.get_providers()[0] == "DmlExecutionProvider" else "CPU"
                return _session
            except Exception:  # noqa: BLE001
                continue
        return None


def device_name() -> str:
    _get_session()
    return _device


_lowpass = None
_bicubic = None


def _get_lowpass() -> np.ndarray:
    global _lowpass, _bicubic
    if _lowpass is None:
        lp = np.load(MODEL_DIR / "sen2sr_lowpass.npy").astype(np.float32)
        # หน้ากากสมมาตรรอบจุดศูนย์กลาง → ใช้ rfft ครึ่งเดียวได้ (เร็วกว่า ~4 เท่า ผลเท่าเดิม)
        lp = np.fft.ifftshift(lp)
        _lowpass = lp[:, : lp.shape[1] // 2 + 1].copy()
        _bicubic = np.load(MODEL_DIR / "sen2sr_bicubic.npy").astype(np.float32)
    return _lowpass


def _run(sess, batch: np.ndarray) -> np.ndarray:
    """CNN (ONNX) + hard constraint (FFT): คงความถี่ต่ำของภาพจริงไว้ ให้ AI เติมเฉพาะรายละเอียด

    out = sr·(1-LP) + lr_up·LP  =  sr + IFFT( FFT(lr_up - sr) · LP )
    """
    from scipy import fft

    (sr,) = sess.run(None, {sess.get_inputs()[0].name: batch})
    lp = _get_lowpass()
    A = _bicubic
    lr_up = np.matmul(np.matmul(A, batch), A.T)
    d = fft.rfft2(lr_up - sr, axes=(-2, -1), workers=-1)
    d *= lp
    return (sr + fft.irfft2(d, s=sr.shape[-2:], axes=(-2, -1), workers=-1)).astype(np.float32)


def super_resolve(
    bands: dict,
    valid: np.ndarray,
    transform: Affine,
    crs: str,
    out_path: Path,
    progress: Callable[[float, str], None] | None = None,
    cancel: Callable[[], bool] | None = None,
) -> dict:
    """เขียน GeoTIFF 4 แบนด์ (R,G,B,N) uint16 (ค่าสะท้อน×10000) ความละเอียด 2.5 ม."""
    progress = progress or (lambda f, m: None)
    h, w = valid.shape
    x = np.stack([np.nan_to_num(bands[b], nan=0.0) for b in ORDER]).astype(np.float32)
    x = np.clip(x, 0, 1.5)
    sess = _get_session()
    H, W = h * SCALE, w * SCALE
    out_tr = transform * Affine.scale(1 / SCALE)
    profile = dict(
        driver="GTiff", width=W, height=H, count=4, dtype="uint16", crs=crs, transform=out_tr,
        nodata=0, tiled=True, blockxsize=512, blockysize=512, compress="deflate", predictor=2,
        BIGTIFF="IF_SAFER",
    )
    step = TILE - 2 * PAD
    ys = list(range(0, h, step))
    xs = list(range(0, w, step))
    total = len(ys) * len(xs)
    xp = np.pad(x, ((0, 0), (PAD, PAD + TILE), (PAD, PAD + TILE)), mode="reflect")
    vp = np.pad(valid, ((PAD, PAD + TILE), (PAD, PAD + TILE)), mode="constant")
    done = 0
    batch_n = 8
    with rasterio.open(out_path, "w", **profile) as dst:
        coords = [(y0, x0) for y0 in ys for x0 in xs]
        for bi in range(0, len(coords), batch_n):
            if cancel and cancel():
                from .stac import Cancelled

                raise Cancelled()
            chunk = coords[bi: bi + batch_n]
            tiles = np.stack([xp[:, y0: y0 + TILE, x0: x0 + TILE] for y0, x0 in chunk])
            if sess is not None:
                try:
                    sr = _run(sess, tiles)
                except Exception:  # noqa: BLE001  GPU มีปัญหากลางทาง → CPU
                    sr = _fallback(tiles)
            else:
                sr = _fallback(tiles)
            for (y0, x0), t in zip(chunk, sr):
                # เก็บเฉพาะส่วนกลาง (ตัดขอบที่ซ้อนทับออก)
                hh = min(step, h - y0)
                ww = min(step, w - x0)
                if hh <= 0 or ww <= 0:
                    continue
                core = t[:, PAD * SCALE: (PAD + hh) * SCALE, PAD * SCALE: (PAD + ww) * SCALE]
                vm = vp[y0 + PAD: y0 + PAD + hh, x0 + PAD: x0 + PAD + ww]
                vm = np.repeat(np.repeat(vm, SCALE, 0), SCALE, 1)
                arr = np.clip(core * 10000, 1, 65535).astype(np.uint16)
                arr[:, ~vm] = 0
                dst.write(arr, window=Window(x0 * SCALE, y0 * SCALE, ww * SCALE, hh * SCALE))
            done += len(chunk)
            progress(done / total, f"AI เพิ่มความละเอียดภาพ ({_device}) {done}/{total}")
    return {"path": str(out_path), "device": _device if sess is not None else "ไม่ใช้ AI (ขยายภาพธรรมดา)"}


def _fallback(tiles: np.ndarray) -> np.ndarray:
    """ถ้าไม่มีโมเดล: ขยายภาพแบบ bicubic"""
    from scipy.ndimage import zoom

    return zoom(tiles, (1, 1, SCALE, SCALE), order=3).astype(np.float32)
