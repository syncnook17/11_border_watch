# ต้องเตรียมสภาพแวดล้อมก่อนโมดูลใดใน core จะ import rasterio / pyogrio / pyproj
from core import sysenv as _sysenv

_sysenv.prepare()
