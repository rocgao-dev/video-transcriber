@echo off
chcp 936 >nul
cd /d "%~dp0"
title 启动流水线

rem 已经在跑就不重复起（避免端口顺延到 8771，两个服务抢活）
netstat -ano | findstr /R /C:":8770 .*LISTENING" >nul 2>&1
if not errorlevel 1 (
  start "" "http://127.0.0.1:8770/"
  exit /b 0
)

call "%~dp0_find_python.bat" faster_whisper
if errorlevel 1 (
  echo [ERROR] 未找到装了 faster-whisper 的 Python。
  echo         请先双击「安装依赖.bat」，或确认 python_path.txt 指向正确的解释器。
  pause
  exit /b 1
)

rem 优先用 pythonw.exe：控制台程序换成 GUI 子系统，不会留黑窗
set "VTPYW=%VTPY%"
set "VTPYW=%VTPYW:python.exe=pythonw.exe%"
if not exist "%VTPYW%" set "VTPYW=%VTPY%"

if not exist "%~dp0pipeline\state" mkdir "%~dp0pipeline\state"

rem start 不等待：服务独立在后台跑，本窗口随即关闭
start "" "%VTPYW%" -u "%~dp0pipeline\web.py" --no-browser

rem 等服务起来再开浏览器（约 3 秒），然后本窗口自动消失
%SystemRoot%\System32\PING.EXE -n 4 127.0.0.1 >nul
start "" "http://127.0.0.1:8770/"
exit
