"""(ใช้ตอนพัฒนาเท่านั้น) แปลงโมเดล SEN2SR-Lite (RGBN x4) จาก PyTorch → ONNX

รัน: .venv-export\\Scripts\\python.exe tools\\export_onnx.py

ผลลัพธ์ใน models/:
  sen2sr_lite_rgbn_x4.onnx  : CNN + bicubic upsample (ออก 2 ค่า: sr, lr_up)
  sen2sr_lowpass.npy         : หน้ากาก low-pass ของ hard constraint (ทำด้วย numpy FFT ใน core/sr.py)
"""
from __future__ import annotations

import importlib.util
import sys
import urllib.request
from pathlib import Path

import numpy as np
import safetensors.torch
import sen2sr  # noqa: F401  (ใช้หา path ของแพ็กเกจ)
import torch

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "models"
CACHE = ROOT / "tools" / "_hf_cache"
HF = "https://huggingface.co/tacofoundation/sen2sr/resolve/main/SEN2SRLite/NonReference_RGBN_x4/"
FILES = ["model.safetensor", "hard_constraint.safetensor", "example_data.safetensor"]


def load_cnn_module():
    import os

    pkg = Path(os.path.dirname(sys.modules["sen2sr"].__file__))
    spec = importlib.util.spec_from_file_location("cnn", pkg / "models" / "opensr_baseline" / "cnn.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def download():
    CACHE.mkdir(parents=True, exist_ok=True)
    for f in FILES:
        p = CACHE / f
        if not p.exists():
            print("download", f)
            urllib.request.urlretrieve(HF + f, p)
    return CACHE


class Wrapper(torch.nn.Module):
    def __init__(self, cnn):
        super().__init__()
        self.cnn = cnn

    def forward(self, x):
        # bicubic upsample ทำใน numpy (core/sr.py) เพราะ Resize ใน ONNX Runtime ช้ามาก
        return torch.clamp(self.cnn(x), min=0.0)


def bicubic_matrix(n_in: int, scale: int, a: float = -0.75) -> np.ndarray:
    """เมทริกซ์ bicubic แบบเดียวกับ torch (align_corners=False, ขอบแบบ clamp)"""
    n_out = n_in * scale
    m = np.zeros((n_out, n_in), np.float64)

    def k(t):
        t = abs(t)
        if t <= 1:
            return (a + 2) * t**3 - (a + 3) * t**2 + 1
        if t < 2:
            return a * t**3 - 5 * a * t**2 + 8 * a * t - 4 * a
        return 0.0

    for i in range(n_out):
        src = (i + 0.5) / scale - 0.5
        f = int(np.floor(src))
        t = src - f
        for j, off in enumerate((-1, 0, 1, 2)):
            idx = min(max(f + off, 0), n_in - 1)
            m[i, idx] += k(t - off) if off <= 0 else k(off - t)
    return m.astype(np.float32)


def hard_constraint_np(sr, lr_up, lowpass):
    from scipy import fft

    sf = fft.fftshift(fft.fft2(sr, axes=(-2, -1), workers=-1), axes=(-2, -1))
    lf = fft.fftshift(fft.fft2(lr_up, axes=(-2, -1), workers=-1), axes=(-2, -1))
    comb = lf * lowpass + sf * (1 - lowpass)
    return np.real(fft.ifft2(fft.ifftshift(comb, axes=(-2, -1)), axes=(-2, -1), workers=-1)).astype(np.float32)


def main():
    cache = download()
    cnnmod = load_cnn_module()
    cnn = cnnmod.CNNSR(4, 4, 24, 4, True, False, 6)
    cnn.load_state_dict(safetensors.torch.load_file(cache / "model.safetensor"))
    cnn.eval()
    lowpass = safetensors.torch.load_file(cache / "hard_constraint.safetensor")["weights"].float()

    OUT.mkdir(exist_ok=True)
    np.save(OUT / "sen2sr_lowpass.npy", lowpass.numpy().astype(np.float32))

    w = Wrapper(cnn).eval()
    x = torch.rand(2, 4, 128, 128) * 0.3
    onnx_path = OUT / "sen2sr_lite_rgbn_x4.onnx"
    torch.onnx.export(
        w, (x,), str(onnx_path), input_names=["lr"], output_names=["sr"],
        dynamic_axes={"lr": {0: "n"}, "sr": {0: "n"}}, opset_version=17, dynamo=False,
    )
    print("saved", onnx_path, onnx_path.stat().st_size // 1024, "KB")

    # ---- ตรวจสอบเทียบกับต้นฉบับ PyTorch ----
    ex = safetensors.torch.load_file(cache / "example_data.safetensor")
    lr = ex["lr"].float()[:, :, :128, :128]
    with torch.no_grad():
        sr_t = torch.clamp(cnn(lr), min=0.0)
        lr_up_t = torch.nn.functional.interpolate(lr, size=sr_t.shape[-2:], mode="bicubic", antialias=True)
        sf = torch.fft.fftshift(torch.fft.fftn(sr_t, dim=(-2, -1)))
        lf = torch.fft.fftshift(torch.fft.fftn(lr_up_t, dim=(-2, -1)))
        ref = torch.real(torch.fft.ifft2(torch.fft.ifftshift(lf * lowpass + sf * (1 - lowpass)))).numpy()

    import onnxruntime as ort

    s = ort.InferenceSession(str(onnx_path), providers=["CPUExecutionProvider"])
    (sr_o,) = s.run(None, {"lr": lr.numpy()})
    # ต้นฉบับใช้ antialias=True (torch ใช้ a=-0.5 แบบ PIL) → เลือกค่า a ที่ตรงที่สุด
    ref_up = lr_up_t.numpy()
    best = None
    for a in (-0.5, -0.75):
        A_ = bicubic_matrix(128, 4, a)
        u = np.einsum("ij,ncjk,lk->ncil", A_, lr.numpy(), A_, optimize=True)
        e = float(np.abs(u - ref_up).max())
        print(f"bicubic a={a}: max err vs torch(antialias) = {e:.6f}")
        if best is None or e < best[0]:
            best = (e, A_, u)
    _, A, up_o = best
    np.save(OUT / "sen2sr_bicubic.npy", A)
    out = hard_constraint_np(sr_o, up_o, lowpass.numpy())
    err = np.abs(out - ref)
    print(f"max abs err = {err.max():.5f}, mean = {err.mean():.6f}, ref range {ref.min():.3f}..{ref.max():.3f}")


if __name__ == "__main__":
    main()
