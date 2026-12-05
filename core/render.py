"""ทำภาพสำหรับแสดงผล (RGB 8 บิต) และเสิร์ฟเป็น tile ให้แผนที่"""
from __future__ import annotations

import io
import threading
from pathlib import Path

import numpy as np
import rasterio
from rasterio.enums import Resampling

_tile_lock = threading.Lock()


def stretch_params(*bands_dicts, valid_masks=None) -> tuple[float, float]:
    """หาช่วงความสว่างร่วมของภาพเก่า/ใหม่ (ใช้ค่าเดียวกันเพื่อให้เทียบกันได้)"""
    vals = []
    for i, bd in enumerate(bands_dicts):
        m = valid_masks[i] if valid_masks else np.ones_like(bd["R"], bool)
        for b in ("R", "G", "B"):
            v = bd[b][m]
            v = v[np.isfinite(v)]
            if v.size:
                vals.append(v[:: max(1, v.size // 200000)])
    if not vals:
        return 0.0, 0.3
    allv = np.concatenate(vals)
    lo, hi = np.percentile(allv, [1.5, 98.5])
    if hi - lo < 0.02:
        hi = lo + 0.02
    return float(lo), float(hi)


def to_uint8(rgb: np.ndarray, lo: float, hi: float, gamma: float = 0.85) -> np.ndarray:
    x = np.clip((rgb - lo) / (hi - lo), 0, 1)
    x = np.power(x, gamma)
    return (x * 254 + 1).astype(np.uint8)


def make_display(sr_tif: Path, out_tif: Path, lo: float, hi: float) -> Path:
    """SR uint16 (R,G,B,N) → RGB uint8 GeoTIFF + overviews (สำหรับแผนที่)"""
    with rasterio.open(sr_tif) as src:
        prof = src.profile.copy()
        prof.update(count=3, dtype="uint8", nodata=0, predictor=1, compress="deflate")
        with rasterio.open(out_tif, "w", **prof) as dst:
            for _, win in src.block_windows(1):
                a = src.read((1, 2, 3), window=win).astype(np.float32) / 10000.0
                nod = src.read(1, window=win) == 0
                u = to_uint8(a, lo, hi)
                u[:, nod] = 0
                dst.write(u, window=win)
    with rasterio.open(out_tif, "r+") as dst:
        f = [2, 4, 8, 16, 32]
        f = [x for x in f if max(dst.width, dst.height) / x >= 64] or [2]
        dst.build_overviews(f, Resampling.average)
        dst.update_tags(ns="rio_overview", resampling="average")
    return out_tif


def write_rgb10(bands: dict, valid: np.ndarray, transform, crs, out_tif: Path, lo: float, hi: float) -> Path:
    """ภาพ 10 ม. (ก่อน AI) เป็น RGB 8 บิต"""
    rgb = np.stack([bands[b] for b in ("R", "G", "B")])
    u = to_uint8(np.nan_to_num(rgb), lo, hi)
    u[:, ~valid] = 0
    with rasterio.open(
        out_tif, "w", driver="GTiff", width=u.shape[2], height=u.shape[1], count=3, dtype="uint8",
        crs=crs, transform=transform, nodata=0, tiled=True, compress="deflate",
    ) as dst:
        dst.write(u)
        dst.build_overviews([2, 4, 8], Resampling.average)
    return out_tif


def read_rgb_preview(tif: Path, max_size: int = 1600) -> np.ndarray:
    """อ่านภาพ RGB uint8 ย่อขนาด (H,W,3) สำหรับ PDF/PNG"""
    with rasterio.open(tif) as src:
        s = max(src.width, src.height) / max_size
        s = max(s, 1)
        w, h = int(src.width / s), int(src.height / s)
        a = src.read((1, 2, 3), out_shape=(3, h, w), resampling=Resampling.average)
    return np.transpose(a, (1, 2, 0))


# ----------------------------------------------------------------------------
# Tile server (Web Mercator XYZ)
# ----------------------------------------------------------------------------

_EMPTY = None


def empty_png() -> bytes:
    global _EMPTY
    if _EMPTY is None:
        from PIL import Image

        b = io.BytesIO()
        Image.new("RGBA", (256, 256), (0, 0, 0, 0)).save(b, "PNG")
        _EMPTY = b.getvalue()
    return _EMPTY


_tls = threading.local()


def _dataset(path: str):
    """เปิดไฟล์ค้างไว้ต่อ thread (ไม่ต้องเปิดไฟล์ใหม่ทุก tile → แผนที่โหลดเร็วขึ้น ~2 เท่า)

    ทุก thread มี GDAL Env ของตัวเองที่เปิดค้างไว้ ไฟล์ที่เปิดภายใต้ Env นี้จึงปิดได้ปลอดภัย
    """
    if getattr(_tls, "env", None) is None:
        _tls.env = rasterio.Env(GDAL_CACHEMAX=512 * 1024 * 1024)  # หน่วยเป็นไบต์! (256 = 256 ไบต์ → ช้าทั้งโปรแกรม)
        _tls.env.__enter__()
        _tls.ds = {}
    ds = _tls.ds.get(path)
    if ds is None or ds.closed:
        if len(_tls.ds) > 16:
            for k in list(_tls.ds)[:8]:
                _tls.ds.pop(k).close()
        ds = _tls.ds[path] = rasterio.open(path)
    return ds


def tile_png(path: str, z: int, x: int, y: int, layer: dict | None = None) -> bytes:
    from rio_tiler.errors import TileOutsideBounds
    from rio_tiler.io import Reader

    layer = layer or {}
    try:
        r = Reader(path, dataset=_dataset(path))
        if not r.tile_exists(x, y, z):
            return empty_png()
        img = r.tile(x, y, z, indexes=layer.get("indexes"), tilesize=256)
        rescale = layer.get("rescale")
        if rescale:
            img.rescale(in_range=rescale)
        return img.render(img_format="PNG", colormap=layer.get("colormap"), ZLEVEL=1)
    except TileOutsideBounds:
        return empty_png()
