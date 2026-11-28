@echo off
rem Updates ERP Autoflow to the latest tested release. Close the program first. Your buyers, formats, ERP login and history are never touched.
rem   update.bat              normal update
rem   update.bat --converge   if this PC's program files differ from the release, save what differs and replace them
cd /d "%~dp0"
if not exist .venv\Scripts\activate.bat (echo Run setup.bat first. & pause & exit /b 1)
call .venv\Scripts\activate.bat
python -m erpflow.updater apply %*
echo.
pause
