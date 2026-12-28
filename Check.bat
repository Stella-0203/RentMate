@echo off
setlocal EnableExtensions
chcp 65001 >nul 2>nul
title RentMate - 诊断
set "ENTRY=%~dp0scripts\personal\entry.ps1"
if not exist "%ENTRY%" (
  echo [RentMate] 未找到运行脚本：%ENTRY%
  echo [RentMate] 请先完整解压 ZIP 交付包，再运行本文件。
  if not defined RENTMATE_NO_PAUSE pause
  exit /b 1
)
powershell -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%ENTRY%" check
set "RC=%ERRORLEVEL%"
if not defined RENTMATE_NO_PAUSE (
  echo.
  if "%RC%"=="0" (
    echo [RentMate] 诊断完成。请查看上方各分区状态与 Overall 结果。
  ) else (
    echo [RentMate] 诊断发现问题，请查看上方“需要处理的问题”与建议（退出码 %RC%）。
  )
  echo [RentMate] 按任意键关闭窗口...
  pause >nul
)
exit /b %RC%
