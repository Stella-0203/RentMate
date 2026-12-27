@echo off
setlocal EnableExtensions
chcp 65001 >nul 2>nul
set "ENTRY=%~dp0scripts\personal\entry.ps1"
if not exist "%ENTRY%" (
  echo [RentMate] entry script not found: %ENTRY%
  exit /b 1
)
powershell -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%ENTRY%" configure-ai
set "RC=%ERRORLEVEL%"
if not "%RC%"=="0" if not defined RENTMATE_NO_PAUSE (
  echo.
  echo [RentMate] ConfigureAI exited with code %RC%. Review the message above.
  pause
)
exit /b %RC%
