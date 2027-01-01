@echo off
setlocal
cd /d "%~dp0"
set "PYTHON=..\.venv\Scripts\python.exe"
if not exist "%PYTHON%" set "PYTHON=python"
"%PYTHON%" -B -m src.paper_desk replay
if errorlevel 1 echo No new replay available. Check the displayed dates.
echo Read-only Paper Desk: http://127.0.0.1:8558/
"%PYTHON%" -B -m src.paper_desk serve
if errorlevel 1 pause
