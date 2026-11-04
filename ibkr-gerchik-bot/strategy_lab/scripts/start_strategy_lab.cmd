@echo off
setlocal
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0lifecycle.ps1" -Action start
exit /b %ERRORLEVEL%
