@echo off
rem For the PC at the company: makes it impossible to push anything from here to GitHub. Pulling updates still works (a public repository needs no login).
cd /d "%~dp0"
git remote set-url --push origin DISABLED_NO_PUSH_FROM_THIS_PC
git config credential.helper ""
git config --unset-all credential.helper >nul 2>nul
echo Pushing from this PC is now disabled.
git remote -v
pause
