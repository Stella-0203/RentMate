@echo off
setlocal EnableExtensions
chcp 65001 >nul 2>nul
title RentMate - 智能识别设置
set "ENTRY=%~dp0scripts\personal\entry.ps1"
if not exist "%ENTRY%" (
  echo [RentMate] 未找到运行脚本：%ENTRY%
  echo [RentMate] 请先完整解压 ZIP 交付包，再运行本文件。
  if not defined RENTMATE_NO_PAUSE pause
  exit /b 1
)
powershell -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%ENTRY%" configure-ai
set "RC=%ERRORLEVEL%"
if not defined RENTMATE_NO_PAUSE (
  echo.
  if "%RC%"=="0" (
    echo [RentMate] 智能识别设置窗口已关闭。基础功能不受影响。
  ) else (
    echo [RentMate] 智能识别设置未正常打开或退出（退出码 %RC%）；基础 RentMate 功能仍可使用。
  )
  echo [RentMate] 按任意键关闭窗口...
  pause >nul
)
exit /b %RC%
