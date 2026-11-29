@echo off
rem Closes ERP Autoflow properly (the ERP window too) and starts it again with the newest code. It refuses while an order is being entered.
rem   restart.bat          by hand (opens the black window, like start.bat)
rem   restart.bat force    only when the program is frozen
cd /d "%~dp0"
if /i "%~1"=="force" goto stop
if not exist .venv\Scripts\python.exe goto stop
.venv\Scripts\python.exe -m erpflow.updater quit
if errorlevel 1 (
  if /i not "%~1"=="quiet" pause
  exit /b 1
)
ping -n 4 127.0.0.1 >nul
:stop
rem Only the program itself ("-m erpflow"): never a browser, never another python program.
powershell -NoProfile -Command "Get-CimInstance Win32_Process | Where-Object { $_.Name -like 'python*' -and $_.CommandLine -match '-m\s+erpflow(\s|$)' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force }"
ping -n 3 127.0.0.1 >nul
if /i "%~1"=="quiet" (wscript "%~dp0ERP Autoflow.vbs" --restarted & exit /b 0)
if /i "%~1"=="window" (call start.bat --restarted) else (call start.bat)
