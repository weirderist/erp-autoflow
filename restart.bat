@echo off
rem Stops a running ERP Autoflow (and only it), then starts it again with the newest code. Do not use while a batch is entering orders: pause the batch first.
cd /d "%~dp0"
powershell -NoProfile -Command "Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -match 'erpflow' -and $_.ProcessId -ne $PID } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force }"
timeout /t 4 /nobreak >nul
call start.bat
