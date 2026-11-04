@echo off
setlocal
set "JOB=%~1"
if "%JOB%"=="" set "JOB=stock-universe-v1.7.2-5y"
set "PATH_JOB=%~dp0..\data\backfill_jobs\%JOB%.json"
if not exist "%PATH_JOB%" (echo BACKFILL_NOT_FOUND job=%JOB%& exit /b 2)
type "%PATH_JOB%"
