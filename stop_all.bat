@echo off
title Stop video-transcriber processes
echo Closing all video-transcriber related processes...
echo.

rem 1) Web console listening on port 8770
for /f "tokens=5" %%P in ('netstat -ano ^| findstr ":8770" ^| findstr LISTENING') do (
  taskkill /PID %%P /F >nul 2>&1
  echo   Web console PID %%P stopped
)

rem 2) Headless Chrome instances owned by this project (cdp_profile / cdp_profile_fresh)
powershell -NoProfile -ExecutionPolicy Bypass -Command "Get-CimInstance Win32_Process -Filter 'Name = ''chrome.exe''' | Where-Object { $_.CommandLine -like '*video-transcriber*cdp_profile*' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue; Write-Host ('  Chrome PID ' + $_.ProcessId + ' stopped') }"

rem 3) Orphan node / python workers launched from this project
powershell -NoProfile -ExecutionPolicy Bypass -Command "Get-CimInstance Win32_Process | Where-Object { $_.Name -in @('python.exe','pythonw.exe','node.exe') -and $_.CommandLine -like '*video-transcriber*pipeline*' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue; Write-Host ('  ' + $_.Name + ' PID ' + $_.ProcessId + ' stopped') }"

echo.
echo Done. Port 8770 should now be free.
pause
