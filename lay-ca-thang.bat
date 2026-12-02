@echo off
cd /d "%~dp0"
title Lay hoa don ca thang
chcp 65001 >nul
set PYTHONUTF8=1
set /p THANG=Nhap thang can lay (vi du 11/2026): 
".venv\Scripts\python.exe" -m trolyhoadon sync %THANG%
pause
