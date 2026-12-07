@echo off
chcp 936 >nul
title 手机 LED 同步控制 · 关闭服务端
setlocal enabledelayedexpansion

set "PID="
for /f "tokens=5" %%a in ('netstat -ano ^| findstr /C:":8765" ^| findstr /I "LISTENING"') do set "PID=%%a"

if not defined PID (
  echo.
  echo 端口 8765 上没有服务在跑，不用做什么。
  echo.
  ping -n 4 127.0.0.1 >nul
  exit /b 0
)

set "CMD="
for /f "usebackq delims=" %%c in (`powershell -NoProfile -Command "(Get-CimInstance Win32_Process -Filter 'ProcessId=%PID%').CommandLine"`) do set "CMD=%%c"

echo.
echo 端口 8765 被 PID %PID% 占着：
echo    %CMD%
echo.
echo %CMD% | findstr /I "main.py" >nul
if errorlevel 1 (
  echo 这不是本服务端，不动它。
  echo 确认无误后可以自己结束：taskkill /F /PID %PID%
  echo.
  pause
  exit /b 1
)

echo 正在关闭……
taskkill /F /PID %PID% >nul 2>nul
ping -n 3 127.0.0.1 >nul

set "LEFT="
for /f "tokens=5" %%a in ('netstat -ano ^| findstr /C:":8765" ^| findstr /I "LISTENING"') do set "LEFT=%%a"
if defined LEFT (
  echo 端口还被 PID !LEFT! 占着，可能又启动了新实例，再关一次这个脚本。
) else (
  echo 已关闭，端口 8765 已释放。
)
echo.
ping -n 4 127.0.0.1 >nul
exit /b 0