@echo off
REM Installs a new version without closing the server window. See tools\update.ps1
cd /d "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0tools\update.ps1" %*
pause
