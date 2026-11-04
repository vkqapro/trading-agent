@echo off
setlocal
set "JOB=%~1"
if "%JOB%"=="" set "JOB=stock-universe-v1.7.2-5y"
powershell.exe -NoProfile -Command "$lock='%~dp0..\data\backfill_jobs\'+('%JOB%')+'.worker.lock'; if(Test-Path $lock){$j=Get-Content -Raw ('%~dp0..\data\backfill_jobs\'+('%JOB%')+'.json')|ConvertFrom-Json; $j.status='PAUSED_OPERATOR'; $j.resume_available=$true; $j.updated_at=[DateTime]::UtcNow.ToString('o'); $j|ConvertTo-Json -Depth 20|Set-Content ('%~dp0..\data\backfill_jobs\'+('%JOB%')+'.json') -Encoding UTF8; Write-Output 'CHECKPOINT_REQUESTED'} else {Write-Output 'NO_ACTIVE_WORKER'}"
