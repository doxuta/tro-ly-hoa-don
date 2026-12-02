@echo off
cd /d "%~dp0"
title Thiet lap Tro ly hoa don
chcp 65001 >nul
set PYTHONUTF8=1
".venv\Scripts\python.exe" -m trolyhoadon setup
pause
