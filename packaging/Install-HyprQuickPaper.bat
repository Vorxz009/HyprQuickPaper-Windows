@echo off
setlocal
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0Install-HyprQuickPaper.ps1"
if errorlevel 1 exit /b %errorlevel%
pause
