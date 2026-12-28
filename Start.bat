@echo off
setlocal EnableExtensions
chcp 65001 >nul 2>nul
title RentMate - 启动
set "ENTRY=%~dp0scripts\personal\entry.ps1"
if not exist "%ENTRY%" (
  echo [RentMate] 未找到运行脚本：%ENTRY%
  echo [RentMate] 请先完整解压 ZIP 交付包，再运行本文件。
  if not defined RENTMATE_NO_PAUSE pause
  exit /b 1
)
powershell -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%ENTRY%" start
set "RC=%ERRORLEVEL%"
if not defined RENTMATE_NO_PAUSE (
  echo.
  if "%RC%"=="0" (
    echo [RentMate] 启动流程完成。请使用上方显示的实际访问地址在浏览器打开 RentMate。
  ) else (
    echo [RentMate] 启动未成功，请查看上方中文提示或运行 Check.bat 诊断（退出码 %RC%）。
  )
  echo [RentMate] 按任意键关闭窗口...
  pause >nul
)
exit /b %RC%
