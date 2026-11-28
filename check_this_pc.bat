@echo off
rem Checks that this version of the program works with this PC's own files (adapter, formats, database). Safe to run any time.
cd /d "%~dp0"
call .venv\Scripts\activate.bat
python -m erpflow.selfcheck
python -m erpflow.updater check
pause
