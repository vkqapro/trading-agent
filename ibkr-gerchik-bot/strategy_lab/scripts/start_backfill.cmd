@echo off
setlocal
set "ROOT=%~dp0..\.."
cd /d "%ROOT%"
set "PYTHON=%LOCALAPPDATA%\Programs\Python\Python312\python.exe"
set "PYTHONPATH=%ROOT%\strategy_lab\.runtime\site-packages"
set "PYTHONNOUSERSITE=1"
set "STRATEGY_LAB_HISTORICAL_ENABLED=true"
if "%~1"=="" set "JOB_ID=stock-universe-v1.7.2-5y"
if not "%~1"=="" set "JOB_ID=%~1"
start "Strategy Lab Backfill" /b "%PYTHON%" -m strategy_lab.worker.backfill "%JOB_ID%" 1> "%ROOT%\strategy_lab\runtime\backfill.log" 2>&1
echo BACKFILL_STARTED job=%JOB_ID% client_id=101
