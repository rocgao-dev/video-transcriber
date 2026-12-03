@echo off
cd /d "%~dp0"
title 环境自检 - 视频合集加工流水线

echo ============================================================
echo   换电脑 / 首次使用：先跑一次这个，看缺什么
echo ============================================================
echo.
echo [1/2] 正在检测 Python 解释器...
call "%~dp0_find_python.bat"
if errorlevel 1 (
  echo.
  echo [ERROR] 没找到 Python。请先安装 Python 3.9 以上：
  echo         https://www.python.org/downloads/
  echo         安装时务必勾选 "Add python.exe to PATH"。
  echo.
  pause
  exit /b 1
)
echo       使用解释器: %VTPY%
echo.
echo [2/2] 正在自检依赖、ffmpeg、模型、端口...
echo.
"%VTPY%" -u "%~dp0pipeline\scripts\check_env.py"
echo.
pause
