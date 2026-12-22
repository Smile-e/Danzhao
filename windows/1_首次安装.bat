@echo off
setlocal EnableExtensions
chcp 65001 >nul
title 单招线索雷达 - 首次安装与环境初始化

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

echo.
echo ================================================================
echo   单招线索雷达（Windows x64） - 首次安装与环境初始化
echo ================================================================
echo   当前目录：%APP_DIR%
echo.

set "PY_EXE="
if exist "%APP_DIR%runtime\python\python.exe" (
  set "PY_EXE=%APP_DIR%runtime\python\python.exe"
  echo [信息] 已检测到内置离线 Python 运行环境，无需联网安装依赖。
  goto :run_setup
)

if exist "%APP_DIR%.venv\Scripts\python.exe" (
  set "PY_EXE=%APP_DIR%.venv\Scripts\python.exe"
  echo [信息] 已检测到本地虚拟环境 .venv。
  goto :run_setup
)

echo [警告] 未检测到内置离线 runtime\python\python.exe，尝试使用本机 Python 初始化...
set "SYS_PY="
where py >nul 2>&1
if not errorlevel 1 (
  py -3 -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 9) else 1)" >nul 2>&1
  if not errorlevel 1 set "SYS_PY=py -3"
)
if not defined SYS_PY (
  where python >nul 2>&1
  if not errorlevel 1 (
    python -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 9) else 1)" >nul 2>&1
    if not errorlevel 1 set "SYS_PY=python"
  )
)

if not defined SYS_PY (
  echo [失败] 未找到内置离线环境，且本机未安装 Python 3.9+。
  echo        请确认已将 ZIP 压缩包完整解压（不要在压缩包预览窗口中直接双击运行）。
  goto :fail
)

echo [信息] 正在创建本地虚拟环境 .venv ...
%SYS_PY% -m venv "%APP_DIR%.venv"
if errorlevel 1 (
  echo [失败] 创建虚拟环境失败，请检查目录写入权限。
  goto :fail
)
set "PY_EXE=%APP_DIR%.venv\Scripts\python.exe"

echo [信息] 正在安装 Playwright 采集依赖（优先清华镜像源）...
"%PY_EXE%" -m pip install --upgrade pip -i https://pypi.tuna.tsinghua.edu.cn/simple
"%PY_EXE%" -m pip install -r "%APP_DIR%collector\requirements.txt" -i https://pypi.tuna.tsinghua.edu.cn/simple
if errorlevel 1 (
  echo [警告] 镜像安装失败，尝试默认源安装...
  "%PY_EXE%" -m pip install -r "%APP_DIR%collector\requirements.txt"
)

:run_setup
"%PY_EXE%" -X utf8 -u "%APP_DIR%scripts\win_helper.py" setup
set "EXIT_CODE=%errorlevel%"
if not "%EXIT_CODE%"=="0" goto :fail

echo [完成] 首次安装与环境初始化已完成！
echo        接下来请双击「2_启动系统.bat」打开单招线索雷达。
echo.
popd >nul 2>&1
pause
exit /b 0

:fail
echo.
echo [失败] 初始化未完全通过，请查看上方红色/FAIL 提示或阅读「常见错误排查.md」。
echo.
popd >nul 2>&1
pause
exit /b 1
