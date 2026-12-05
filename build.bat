@echo off
chcp 65001 >nul
rem ===== สร้างโปรแกรม S.BorderWatch.exe (โฟลเดอร์พกพา) =====
cd /d "%~dp0"

if not exist .venv\Scripts\python.exe (
  echo [1/4] สร้าง Python venv ...
  py -3.14 -m venv .venv || goto :err
)
echo [2/4] ติดตั้งไลบรารี ...
.venv\Scripts\python.exe -m pip install -q -r requirements.txt || goto :err

for %%M in (sen2sr_lite_rgbn_x4.onnx buildings_whu_unetpp.onnx objects_yolo11s_obb_dota.onnx) do (
  if not exist models\%%M (
    echo !! ไม่พบโมเดล AI models\%%M  ให้รัน tools\export_onnx.py และ tools\export_detect.py ก่อน ^(ดู README_TH.md^)
    goto :err
  )
)
if not exist assets\borderwatch.ico .venv\Scripts\python.exe tools\make_icon.py

echo [3/4] สร้าง .exe ด้วย PyInstaller ...
.venv\Scripts\python.exe -m PyInstaller --noconfirm --clean build.spec || goto :err

rem AGPL-3.0 (YOLO11): แนบซอร์สโค้ดของโปรแกรมไปกับไฟล์แจกด้วย
powershell -NoProfile -Command "Compress-Archive -Path app.py,core,server,web,tools\*.py,tests,requirements.txt,build.spec,build.bat,README_TH.md,THIRD_PARTY_NOTICES.md -DestinationPath dist\S.BorderWatch\source_code.zip -Force" || goto :err
copy /Y THIRD_PARTY_NOTICES.md dist\S.BorderWatch\ >nul
copy /Y README_TH.md dist\S.BorderWatch\ >nul
powershell -NoProfile -Command "Copy-Item -LiteralPath 'tools\check_system.bat' -Destination ('dist\S.BorderWatch\' + [char]0x0E15 + [char]0x0E23 + [char]0x0E27 + [char]0x0E08 + [char]0x0E23 + [char]0x0E30 + [char]0x0E1A + [char]0x0E1A + '.bat') -Force" || goto :err

echo [4/4] บีบอัดเป็น zip สำหรับแจก ...
.venv\Scripts\python.exe tools\make_zip.py dist\S.BorderWatch dist\S.BorderWatch.zip || goto :err

echo.
echo เสร็จแล้ว: dist\S.BorderWatch\S.BorderWatch.exe  และ  dist\S.BorderWatch.zip
exit /b 0

:err
echo.
echo *** สร้างไม่สำเร็จ ***
exit /b 1
