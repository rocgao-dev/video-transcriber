# -*- coding: utf-8 -*-
"""生成「无窗口启动 / 停止」脚本（GBK + CRLF，符合本项目 bat 惯例）。"""
import os

BASE = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

START = r"""@echo off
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
"""

STOP = r"""@echo off
chcp 936 >nul
setlocal enabledelayedexpansion
set KILLED=0
for %%P in (8770 8771 8772 8773) do (
  for /f "tokens=5" %%A in ('netstat -ano ^| findstr /R /C:":%%P .*LISTENING"') do (
    echo 停止端口 %%P 上的服务（PID %%A）
    taskkill /F /PID %%A >nul 2>&1
    set KILLED=1
  )
)
if "!KILLED!"=="0" (
  echo 没有发现正在运行的流水线服务。
) else (
  echo 已停止。
)
%SystemRoot%\System32\PING.EXE -n 3 127.0.0.1 >nul
"""


def w(path, text):
    with open(path, "w", encoding="gbk", newline="\r\n") as f:
        f.write(text)
    print("written:", os.path.basename(path), os.path.getsize(path))


w(os.path.join(BASE, "启动流水线-无窗口.bat"), START)
w(os.path.join(BASE, "停止流水线.bat"), STOP)

# 旧的 VBS 方案在部分环境被脚本宿主策略拦，删掉避免误点
vbs = os.path.join(BASE, "启动流水线-无窗口.vbs")
if os.path.exists(vbs):
    os.remove(vbs)
    print("removed: 启动流水线-无窗口.vbs")
