# -*- mode: python ; coding: utf-8 -*-
# PyInstaller: สร้างโฟลเดอร์พกพา dist/S.BorderWatch/S.BorderWatch.exe
from PyInstaller.utils.hooks import collect_data_files, collect_dynamic_libs, collect_submodules

hidden = (
    collect_submodules("uvicorn")
    + collect_submodules("rasterio")
    + collect_submodules("pyogrio")
    + collect_submodules("rio_tiler")
    + collect_submodules("planetary_computer")
    + collect_submodules("pystac_client")
    + ["webview.platforms.edgechromium", "webview.platforms.winforms", "clr"]
)

datas = [
    ("web", "web"),
    ("models", "models"),
]
for pkg in ("rasterio", "pyproj", "pyogrio", "morecantile", "rio_tiler", "pystac", "pystac_client", "webview", "certifi"):
    datas += collect_data_files(pkg)

binaries = collect_dynamic_libs("onnxruntime") + collect_dynamic_libs("mgrs") + collect_dynamic_libs("webview")

a = Analysis(
    ["app.py"],
    pathex=["."],
    binaries=binaries,
    datas=datas,
    hiddenimports=hidden,
    excludes=["torch", "tkinter", "matplotlib", "IPython", "pytest", "playwright"],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="S.BorderWatch",
    console=False,
    icon="assets/borderwatch.ico",
    version=None,
)
coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name="S.BorderWatch")
