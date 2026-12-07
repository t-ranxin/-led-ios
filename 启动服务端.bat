@echo off
chcp 936 >nul
title 手机 LED 同步控制 · 服务端
cd /d "%~dp0电脑服务端"
if errorlevel 1 (
  echo.
  echo 找不到「电脑服务端」目录。可能文件被挪走，或者目录名被改过。
  echo.
  pause
  exit /b 1
)

rem ---------- 已经在跑：问一下是接管重启，还是只开面板 ----------
set "OLDPID="
for /f "tokens=5" %%a in ('netstat -ano ^| findstr /C:":8765" ^| findstr /I "LISTENING"') do set "OLDPID=%%a"
if not defined OLDPID goto :start_server

echo.
echo 端口 8765 已经有东西在跑了（PID %OLDPID%）：
echo    有的服务是后台起的，桌面上根本没有黑窗口，所以「关掉窗口」关不掉它。
echo.
echo    [Y] 关掉它，重新启动一份干净的（改过代码、或想彻底重置时用）
echo    [N] 不动它，只打开浏览器面板（默认）
echo.
choice /c YN /t 10 /d N /m "请选择（10 秒不选按 N）"
if errorlevel 2 goto :open_only

set "OLDCMD="
for /f "usebackq delims=" %%c in (`powershell -NoProfile -Command "(Get-CimInstance Win32_Process -Filter 'ProcessId=%OLDPID%').CommandLine"`) do set "OLDCMD=%%c"
echo %OLDCMD% | findstr /I "main.py" >nul
if errorlevel 1 (
  echo.
  echo 占着 8765 的不是本服务端，不敢动它：
  echo     %OLDCMD%
  echo 请自己确认后处理，或者换端口：python main.py --port 8775
  echo.
  pause
  exit /b 1
)
echo.
echo 正在关闭旧服务（PID %OLDPID%）……
taskkill /F /PID %OLDPID% >nul 2>nul
ping -n 3 127.0.0.1 >nul
netstat -ano | findstr /C:":8765" | findstr /I "LISTENING" >nul
if not errorlevel 1 (
  echo 端口还占着，多半是又起了新实例，或者是杀不掉。请用「关闭服务端.bat」，或任务管理器结束。
  echo.
  pause
  exit /b 1
)

:start_server
rem ---------- 找 Python ----------
set "PY="
python -V >nul 2>nul
if not errorlevel 1 set "PY=python"
if not defined PY (
  py -3 -V >nul 2>nul
  if not errorlevel 1 set "PY=py -3"
)
if not defined PY (
  if exist "E:\Program Files (x86)\Python310\python.exe" set "PY=E:\Program Files (x86)\Python310\python.exe"
)
if not defined PY (
  echo.
  echo 没找到 Python，服务端起不来。
  echo 去 https://www.python.org/downloads/ 装一个 3.10 以上版本，
  echo 安装时务必勾选 "Add python.exe to PATH"，然后再双击本文件。
  echo.
  pause
  exit /b 1
)

rem ---------- 启动 ----------
echo.
echo 用 %PY% 启动服务端，2 秒后自动打开面板……
echo 关掉这个窗口 = 停止服务（本次就是它自己在跑，关窗即退）。
echo.
start "" /min cmd /c "ping -n 3 127.0.0.1 >nul & start http://127.0.0.1:8765/"
%PY% main.py --port 8765

echo.
echo 服务已经停下来了。要再启动就双击本文件；面板打不开时先跑「关闭服务端.bat」。
pause
exit /b 0

:open_only
echo.
echo 不重启，直接打开面板：http://127.0.0.1:8765/
start "" http://127.0.0.1:8765/
ping -n 5 127.0.0.1 >nul
exit /b 0