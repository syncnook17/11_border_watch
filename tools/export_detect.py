"""(ใช้ตอนพัฒนาเท่านั้น) แปลงโมเดล GeoAI → ONNX

1) อาคาร/หลังคา: UNet++ EfficientNet-B4 เทรนจาก WHU Building (0.3 ม.)  — Apache-2.0
   https://huggingface.co/giswqs/whu-building-unetplusplus-efficientnet-b4
2) รถ/เรือ/เฮลิคอปเตอร์ ฯลฯ: Ultralytics YOLO11s-OBB เทรนจาก DOTA v1   — AGPL-3.0

รัน: .venv-export\\Scripts\\python.exe tools\\export_detect.py
"""
from __future__ import annotations

import json
import shutil
import urllib.request
from pathlib import Path

import numpy as np
import torch

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "models"
CACHE = ROOT / "tools" / "_hf_cache"
WHU = "https://huggingface.co/giswqs/whu-building-unetplusplus-efficientnet-b4/resolve/main/"


class SegWrap(torch.nn.Module):
    def __init__(self, m):
        super().__init__()
        self.m = m

    def forward(self, x):  # x: (N,3,512,512) ค่า 0..1
        return torch.softmax(self.m(x), dim=1)[:, 1:2]  # ความน่าจะเป็น "อาคาร"


def export_buildings():
    import segmentation_models_pytorch as smp

    CACHE.mkdir(parents=True, exist_ok=True)
    for f in ("config.json", "model.pth"):
        p = CACHE / f"whu_{f}"
        if not p.exists():
            print("download", f)
            urllib.request.urlretrieve(WHU + f, p)
    cfg = json.loads((CACHE / "whu_config.json").read_text())
    print("config", cfg)
    model = smp.UnetPlusPlus(encoder_name=cfg.get("encoder_name", "efficientnet-b4"), encoder_weights=None,
                             in_channels=cfg.get("in_channels", 3), classes=cfg.get("num_classes", cfg.get("classes", 2)))
    sd = torch.load(CACHE / "whu_model.pth", map_location="cpu", weights_only=False)
    if isinstance(sd, dict) and "state_dict" in sd:
        sd = sd["state_dict"]
    if isinstance(sd, dict) and "model_state_dict" in sd:
        sd = sd["model_state_dict"]
    sd = {k.removeprefix("model.").removeprefix("module."): v for k, v in sd.items()}
    missing, unexpected = model.load_state_dict(sd, strict=False)
    print("missing", len(missing), "unexpected", len(unexpected))
    assert not missing, missing[:5]
    model.eval()
    w = SegWrap(model).eval()
    x = torch.rand(1, 3, 512, 512)
    out = OUT / "buildings_whu_unetpp.onnx"
    torch.onnx.export(w, (x,), str(out), input_names=["image"], output_names=["prob"],
                      dynamic_axes={"image": {0: "n"}, "prob": {0: "n"}}, opset_version=17, dynamo=False)
    import onnxruntime as ort

    s = ort.InferenceSession(str(out), providers=["CPUExecutionProvider"])
    with torch.no_grad():
        ref = w(x).numpy()
    got = s.run(None, {"image": x.numpy()})[0]
    print("buildings onnx", out.stat().st_size // 1e6, "MB  max err", float(np.abs(ref - got).max()))


def export_yolo():
    from ultralytics import YOLO

    m = YOLO("yolo11s-obb.pt")
    print("classes", m.names)
    p = m.export(format="onnx", imgsz=1024, opset=17, dynamic=False, simplify=False)
    dst = OUT / "objects_yolo11s_obb_dota.onnx"
    shutil.move(p, dst)
    (OUT / "objects_yolo11s_obb_dota.json").write_text(json.dumps({"names": m.names, "imgsz": 1024}, ensure_ascii=False))
    print("yolo onnx", dst, dst.stat().st_size // 1e6, "MB")


if __name__ == "__main__":
    OUT.mkdir(exist_ok=True)
    export_buildings()
    export_yolo()
