@echo off
rem Dev Claude: Claude Code as the developer on this PC, with YOUR Claude login and usage. It asks before it runs or changes things.
rem The instructions it works by are in docs\DEV_CLAUDE.md.
cd /d "%~dp0"
set ANTHROPIC_API_KEY=
set ANTHROPIC_AUTH_TOKEN=
rem The program may have loaded the ERP login into its environment: this window must not get it.
set ERP_USER=
set ERP_PASSWORD=
if not exist data\dev_orders mkdir data\dev_orders
where claude >nul 2>nul || (echo Claude Code was not found. Install it, run "claude" once and log in. & pause & exit /b 1)
echo Put the order PDFs into:  %~dp0data\dev_orders
call claude "Read docs/DEV_CLAUDE.md and follow it." --disallowedTools "Read(./.env)"
pause
