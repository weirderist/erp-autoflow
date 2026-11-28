@echo off
rem Puts "ERP Autoflow" and "ERP Inbox" on the Desktop. Safe to run again (e.g. after moving the inbox in Settings).
cd /d "%~dp0"
if not exist .venv\Scripts\activate.bat (echo Run setup.bat first. & pause & exit /b 1)
call .venv\Scripts\activate.bat
python tools\make_shortcuts.py %*
pause
