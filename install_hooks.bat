@echo off
rem Turns on the leak check for every commit and push of this folder (run once on every PC where you use git).
cd /d "%~dp0"
git config core.hooksPath tools/hooks
echo Leak check is on: commits and pushes that contain company or buyer information will be refused.
echo Put every name that must never be public (buyers, your company, people, the ERP address) into site\denylist.txt, one per line.
pause
