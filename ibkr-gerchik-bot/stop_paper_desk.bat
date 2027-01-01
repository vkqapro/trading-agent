@echo off
REM ============================================================================
REM  Paper Desk - stop services
REM
REM  Stops ONLY what start_paper_desk started (pid-tracked under
REM  runtime/paper_desk/services/, identity verified before killing).
REM
REM  Never touched here:
REM    - TWS: shared with the collector and the rest of the trading stack
REM    - LP/PRB worker: stop it safely with
REM        python -m src.paper_desk halt
REM      (drains exposure and preserves closed-trade evidence; killing it
REM      mid-session would leave brackets unmanaged)
REM ============================================================================
setlocal EnableExtensions
cd /d "%~dp0"
set "PYTHON=python"
if exist "..\.venv\Scripts\python.exe" set "PYTHON=..\.venv\Scripts\python.exe"

"%PYTHON%" -B -m src.paper_desk.services stop

echo.
if /i not "%~1"=="nopause" pause
endlocal