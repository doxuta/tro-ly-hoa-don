@echo off
cd /d "%~dp0"
title Cap nhat Tro ly hoa don
echo Dang tai ban moi nhat tu GitHub...
git pull --ff-only
if errorlevel 1 (
  echo Loi: khong cap nhat duoc. Kiem tra mang hoac xem thong bao o tren.
  pause
  exit /b 1
)
".venv\Scripts\python.exe" -m pip install -r requirements.txt
echo.
echo Cap nhat xong. Neu chuong trinh dang chay, dong cua so chay.bat roi mo lai.
pause
