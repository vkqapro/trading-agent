@echo off
setlocal
cd /d "%~dp0"
set "PYTHON=..\.venv\Scripts\python.exe"
if not exist "%PYTHON%" set "PYTHON=python"
echo Paper Desk shadow observer. Local cache only. No IBKR connection or orders. Ctrl+C to stop.
"%PYTHON%" -B -m src.paper_desk shadow --watch
if errorlevel 1 pause
