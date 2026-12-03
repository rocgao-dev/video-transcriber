@echo off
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
