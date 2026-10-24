@echo off
echo Fixing Hermes desktop plugin links...
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0fix-plugin-links.ps1"
echo.
pause
