@echo off
cd /d "%~dp0"
chcp 65001 >nul
set PYTHONUTF8=1
".venv\Scripts\python.exe" -m trolyhoadon beec-record %1
pause
