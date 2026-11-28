@echo off
rem Records clicks in a browser as Playwright code:  record.bat <name> <url>
rem The recording is saved to data\recordings\<name>.py ; turn it into steps with tools\steps_from_codegen.py
cd /d "%~dp0"
if "%~2"=="" (echo Usage: record.bat name url & exit /b 1)
call .venv\Scripts\activate.bat
if not exist data\recordings mkdir data\recordings
python -m playwright codegen --target python -o data\recordings\%~1.py --user-data-dir data\browser_profile "%~2"
echo Saved data\recordings\%~1.py
pause
