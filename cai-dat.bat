@echo off
setlocal
cd /d "%~dp0"
title Cai dat Tro ly hoa don
echo ============================================
echo   CAI DAT TRO LY HOA DON
echo ============================================
set "PY="
where py >nul 2>nul && py -3.12 -c "import sys" >nul 2>nul && set "PY=py -3.12"
if not defined PY where py >nul 2>nul && py -3 -c "import sys; assert sys.version_info >= (3, 11)" >nul 2>nul && set "PY=py -3"
if not defined PY where python >nul 2>nul && python -c "import sys; assert sys.version_info >= (3, 11)" >nul 2>nul && set "PY=python"
if not defined PY (
  echo Chua co Python 3.11 tro len. Dang cai Python 3.12 bang winget...
  winget install -e --id Python.Python.3.12 --scope user --accept-package-agreements --accept-source-agreements
  echo.
  echo Da cai xong Python. HAY DONG CUA SO NAY roi chay lai cai-dat.bat
  pause
  exit /b 1
)
echo Dung Python: %PY%
if not exist ".venv\Scripts\python.exe" (
  %PY% -m venv .venv
  if errorlevel 1 (
    echo Loi: khong tao duoc moi truong Python.
    pause
    exit /b 1
  )
)
".venv\Scripts\python.exe" -m pip install --upgrade pip
".venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 (
  echo Loi: khong cai duoc thu vien. Kiem tra mang Internet roi chay lai.
  pause
  exit /b 1
)
if not exist "config.toml" copy /y "config.example.toml" "config.toml" >nul
echo.
echo Cai dat xong. Buoc tiep theo: chay thiet-lap.bat
pause
