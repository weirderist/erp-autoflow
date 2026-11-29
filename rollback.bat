@echo off
rem Goes back to the version before the last update (if the new one misbehaves). Close the program first.
cd /d "%~dp0"
call .venv\Scripts\activate.bat
python -m erpflow.updater rollback %*
echo.
pause
