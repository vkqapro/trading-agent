@echo off
setlocal
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0lifecycle.ps1" -Action status
set "OWNERSHIP=%ERRORLEVEL%"
if not "%OWNERSHIP%"=="0" exit /b %OWNERSHIP%
curl.exe --noproxy "*" --max-time 5 -sS http://127.0.0.1:8560/api/health
exit /b %ERRORLEVEL%
