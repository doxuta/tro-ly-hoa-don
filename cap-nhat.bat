@echo off
cd /d "%~dp0"
title Cap nhat Tro ly hoa don
set TLHD_MODE=update
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0cai-dat.ps1" & pause & exit /b
