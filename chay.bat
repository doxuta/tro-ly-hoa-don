@echo off
cd /d "%~dp0"
title Tro ly hoa don - DANG CHAY (dong cua so nay de tat)
chcp 65001 >nul
set PYTHONUTF8=1
:lap
".venv\Scripts\python.exe" -m trolyhoadon run
if "%errorlevel%"=="3" goto dangchay
echo.
echo Chuong trinh vua dung. Tu chay lai sau 15 giay (dong cua so nay de tat han)...
timeout /t 15 >nul
goto lap
:dangchay
echo Tro ly hoa don dang chay o mot cua so khac roi.
timeout /t 8 >nul
