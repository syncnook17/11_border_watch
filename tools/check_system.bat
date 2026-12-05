@echo off
rem BorderWatch system check: double-click, wait about 1 minute, then send selftest.txt back
cd /d "%~dp0"
echo Checking BorderWatch on this computer (about 1 minute)...
start "" /wait S.BorderWatch.exe --selftest
if exist "%~dp0selftest.txt" (
  start "" notepad "%~dp0selftest.txt"
) else (
  start "" notepad "%TEMP%\borderwatch_selftest.txt"
)
