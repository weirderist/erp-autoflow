@echo off
rem One-time setup on a new PC. Safe to run again.
cd /d "%~dp0"
echo.
echo === ERP Autoflow setup ===
where py >nul 2>nul && (set PY=py -3) || (where python >nul 2>nul && (set PY=python) || (echo Python 3.11 or newer is not installed. Get it from python.org and tick "Add to PATH". & pause & exit /b 1))
if not exist .venv (
  echo Creating the private Python environment...
  %PY% -m venv .venv || (echo Could not create .venv & pause & exit /b 1)
)
call .venv\Scripts\activate.bat
python -m pip install --upgrade pip >nul
echo Installing packages (needs internet, a few minutes)...
pip install -r requirements.txt || (echo Package install failed & pause & exit /b 1)
if not exist .env copy .env.example .env >nul
for %%D in (inbox data formats) do if not exist %%D mkdir %%D
echo.
echo --- checks ---
where tesseract >nul 2>nul && (echo Tesseract OCR: found) || (echo Tesseract OCR: NOT found. Only needed for scanned PDFs. Install from github.com/UB-Mannheim/tesseract/wiki and add it to PATH.)
where claude >nul 2>nul && (echo Claude Code: found) || (echo Claude Code: NOT found. Install the native version from claude.com/claude-code, then run "claude" once and log in.)
python -c "import sys; print('Python', sys.version.split()[0])"
echo.
echo Setup finished. Open the ERP login details in ".env", then double-click start.bat
pause
