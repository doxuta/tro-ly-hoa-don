@echo off
cd /d "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -Command "$s=(New-Object -ComObject WScript.Shell).CreateShortcut([Environment]::GetFolderPath('Startup') + '\Tro ly hoa don.lnk'); $s.TargetPath='%~dp0chay.bat'; $s.WorkingDirectory='%~dp0'; $s.WindowStyle=7; $s.Save()"
if errorlevel 1 (
  echo Loi: khong tao duoc loi tat khoi dong.
) else (
  echo Xong: Tro ly hoa don se tu chay ^(thu nho^) moi khi mo may.
)
pause
