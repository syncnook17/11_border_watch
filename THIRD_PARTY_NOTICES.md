# ลิขสิทธิ์ซอฟต์แวร์และโมเดล AI ที่ใช้ใน BorderWatch

| ส่วนประกอบ | ใช้ทำอะไร | สัญญาอนุญาต |
|---|---|---|
| **Ultralytics YOLO11s-OBB** (เทรนจาก DOTA v1) | ตรวจหายานพาหนะ / เรือ / อากาศยาน | **AGPL-3.0** — ผู้รับโปรแกรมมีสิทธิ์ได้รับซอร์สโค้ดทั้งหมด (แนบไว้ใน `source_code.zip`) การนำไปใช้เชิงพาณิชย์แบบปิดซอร์สต้องซื้อ Ultralytics Enterprise License |
| UNet++ EfficientNet-B4 (WHU Building) — giswqs/whu-building-unetplusplus-efficientnet-b4 | ตรวจหาอาคาร / หลังคา / เพิง | Apache-2.0 |
| SEN2SR-Lite (ESA OpenSR / tacofoundation) | เพิ่มความละเอียดภาพ Sentinel-2 (10 → 2.5 ม.) | ดูเงื่อนไขที่ https://github.com/ESAOpenSR/sen2sr |
| ONNX Runtime + DirectML | รันโมเดล AI บน GPU/CPU | MIT |
| GDAL / rasterio / pyogrio / pyproj / shapely / rio-tiler | อ่าน-เขียนข้อมูล GIS | MIT / BSD |
| FastAPI / uvicorn / pywebview | หน้าต่างโปรแกรมและระบบภายใน | MIT / BSD |
| Leaflet / Leaflet.draw | แผนที่ | BSD-2 / MIT |
| ฟอนต์ Sarabun | ตัวอักษรไทย | SIL Open Font License 1.1 |

## ข้อมูล
- ภาพ Copernicus Sentinel-2 (ESA) และ Landsat 8/9 (USGS/NASA) ผ่าน Microsoft Planetary Computer — ใช้ได้โดยเสรี
- แผนที่พื้นหลัง Google Hybrid — การเรียก tile ของ Google โดยตรงไม่ตรงตามเงื่อนไขการใช้งานของ Google เหมาะสำหรับใช้ภายในหน่วยงานเท่านั้น (สำรอง: Esri World Imagery)

## หมายเหตุการเลือกโมเดล
ไม่ใช้โมเดลที่มีแกน DINOv3 (เช่น hotosm/dinov3s-buildings) เพราะสัญญาอนุญาต DINOv3 ของ Meta
ห้ามการใช้งาน "ที่เกี่ยวข้องกับวัตถุประสงค์ทางทหารหรือสงคราม" ซึ่งขัดกับลักษณะงานของโปรแกรมนี้
