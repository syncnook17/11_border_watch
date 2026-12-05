@echo off
chcp 65001 >nul
rem ===== โหมดนักพัฒนา: เปิด BorderWatch ในเว็บเบราว์เซอร์ (http://127.0.0.1:8000) =====
rem - แก้ไฟล์ใน core\ หรือ server\ แล้ว server จะรีสตาร์ตเอง (ไฟล์ที่เปิดไว้จะหายไป ต้องกด F5 และเพิ่มไฟล์ใหม่)
rem - แก้ไฟล์ใน web\ แล้วกด Ctrl+F5 ในเบราว์เซอร์
rem - ปิด: กด Ctrl+C ในหน้าต่างนี้ หรือปิดหน้าต่าง
rem - เปลี่ยนพอร์ต: dev.bat 8010
cd /d "%~dp0"
.venv\Scripts\python.exe tools\dev_server.py %1
pause
