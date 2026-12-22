@echo off
setlocal EnableExtensions
chcp 65001 >nul
title 单招线索雷达 - 停止系统

set "APP_DIR=%~dp0"
pushd "%APP_DIR%" >nul 2>&1
if errorlevel 1 (
  echo [错误] 无法进入程序目录：%APP_DIR%
  pause
  exit /b 1
)

set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
if not defined RADAR_PORT set "RADAR_PORT=8765"

set "PY_EXE="
if exist "%APP_DIR%runtime\python\python.exe" (
  set "PY_EXE=%APP_DIR%runtime\python\python.exe"
) else if exist "%APP_DIR%.venv\Scripts\python.exe" (
  set "PY_EXE=%APP_DIR%.venv\Scripts\python.exe"
) else (
  echo [失败] 未找到 Python 运行环境，无法校验实例归属并停止服务。
  echo        请确认已将交付压缩包完整解压（保留 runtime 目录），切勿盲目结束系统中的其他进程。
  echo.
  popd >nul 2>&1
  pause
  exit /b 1
)

"%PY_EXE%" -X utf8 -u "%APP_DIR%scripts\win_helper.py" stop --port %RADAR_PORT%
set "EXIT_CODE=%errorlevel%"

echo.
popd >nul 2>&1
pause
exit /b %EXIT_CODE%
