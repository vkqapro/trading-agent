@echo off
REM ============================================================================
REM  Paper Desk - start all dependencies
REM    1. TWS (paper gateway, port 7497)  - launched if missing, NEVER stopped
REM    2. Market-data collector (client id 17, keeps memory/bars fresh)
REM    3. Dashboard monitor (port 8558, read-only)
REM    4. Nightly LP/PRB scan (skipped when today's scan already exists)
REM
REM  Services that are already running are reused, never duplicated.
REM  Double-click to run. Pass "nopause" to skip the final pause (scripts/CI).
REM ============================================================================
setlocal EnableExtensions
cd /d "%~dp0"
set "PYTHON=python"
if exist "..\.venv\Scripts\python.exe" set "PYTHON=..\.venv\Scripts\python.exe"

"%PYTHON%" -B -m src.paper_desk.services start %*

echo.
if /i not "%~1"=="nopause" pause
endlocal