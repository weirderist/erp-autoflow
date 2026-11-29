@echo off
rem Starts ERP Autoflow and opens its window. Keep this black window open while working; closing it stops the program.
cd /d "%~dp0"
if not exist .venv\Scripts\activate.bat (echo Run setup.bat first. & pause & exit /b 1)
call .venv\Scripts\activate.bat
python -m erpflow %*
if errorlevel 1 pause
