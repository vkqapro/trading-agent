@echo off
setlocal
set "JOB=%~1"
if "%JOB%"=="" set "JOB=stock-universe-v1.7.2-5y"
powershell.exe -NoProfile -Command "$p='%~dp0..\data\backfill_jobs\'+('%JOB%')+'.json'; $j=Get-Content -Raw $p|ConvertFrom-Json; $j.status='PAUSED_OPERATOR'; $j.resume_available=$true; $j.updated_at=[DateTime]::UtcNow.ToString('o'); $j|ConvertTo-Json -Depth 20|Set-Content $p -Encoding UTF8"
echo BACKFILL_PAUSED job=%JOB%
