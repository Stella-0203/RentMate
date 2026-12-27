@echo off
setlocal EnableExtensions
chcp 65001 >nul 2>nul
set "ENTRY=%~dp0scripts\personal\entry.ps1"
if not exist "%ENTRY%" (
  echo [RentMate] entry script not found: %ENTRY%
  exit /b 1
)
powershell -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%ENTRY%" install
exit /b %ERRORLEVEL%
