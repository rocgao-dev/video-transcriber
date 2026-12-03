@echo off
cd /d "%~dp0"
title 视频合集加工流水线 - 本地控制台

rem  复用项目自带的解释器探测：需要一个装了 faster_whisper 的 Python
echo  正在检测 Python 解释器...
call "%~dp0_find_python.bat" faster_whisper
if errorlevel 1 (
  echo.
  echo [ERROR] 未找到装了 faster-whisper 的 Python。
  echo         请先双击「安装依赖.bat」，或确认 python_path.txt 指向正确的解释器。
  echo.
  pause
  exit /b 1
)
echo  使用解释器: %VTPY%
echo.
echo 正在启动流水线控制台，浏览器将自动打开。
echo 请保持本窗口开启；关闭窗口即停止服务。
echo.
"%VTPY%" -u "%~dp0pipeline\web.py" %*
echo.
echo [服务已退出] 上面的信息是退出原因，按任意键关闭窗口。
pause
