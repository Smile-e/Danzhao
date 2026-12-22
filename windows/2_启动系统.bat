@echo off
setlocal EnableExtensions
chcp 65001 >nul
title 单招线索雷达 - 启动系统

set "APP_DIR=%~dp0"
pushd "%APP_DIR%" >nul 2>&1
if errorlevel 1 (
  echo [错误] 无法进入程序目录：%APP_DIR%
  pause
  exit /b 1
)

set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
set "RADAR_AUTO_SEED_DEMO=0"
if not defined RADAR_PORT set "RADAR_PORT=8765"

set "PY_EXE="
if exist "%APP_DIR%runtime\python\python.exe" (
  set "PY_EXE=%APP_DIR%runtime\python\python.exe"
) else if exist "%APP_DIR%.venv\Scripts\python.exe" (
  set "PY_EXE=%APP_DIR%.venv\Scripts\python.exe"
) else (
  echo [失败] 未找到 Python 运行环境。
  echo        请先将压缩包完整解压，然后双击「1_首次安装.bat」。
  echo.
  popd >nul 2>&1
  pause
  exit /b 1
)

"%PY_EXE%" -X utf8 -u "%APP_DIR%scripts\win_helper.py" start --port %RADAR_PORT%
set "EXIT_CODE=%errorlevel%"

if "%EXIT_CODE%"=="0" (
  echo 提示：服务已在后台运行，关闭此提示窗口不会停止系统。
  echo       如需停止服务，请双击「4_停止系统.bat」。
  echo.
  popd >nul 2>&1
  pause
  exit /b 0
)

echo.
echo [失败] 启动失败，请查看上方日志信息，或双击「3_环境检查.bat」排查原因。
echo.
popd >nul 2>&1
pause
exit /b %EXIT_CODE%
