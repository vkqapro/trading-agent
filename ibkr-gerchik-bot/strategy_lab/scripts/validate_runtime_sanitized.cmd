@echo off
setlocal
set "ROOT=%~dp0..\.."
set "PATH=C:\Windows\System32;C:\Windows;%LOCALAPPDATA%\Programs\Python\Python312;%LOCALAPPDATA%\Programs\Python\Python312\DLLs"
set "PYTHONHOME="
set "PYTHONPATH=%ROOT%\strategy_lab\.runtime\site-packages"
set "PYTHONNOUSERSITE=1"
"%LOCALAPPDATA%\Programs\Python\Python312\python.exe" -c "import ssl,ctypes,asyncio,fastapi,uvicorn,pandas,numpy,httpx,ib_insync,eventkit,openpyxl,requests,tzdata; assert ssl.OPENSSL_VERSION; asyncio.set_event_loop(asyncio.new_event_loop()); from ib_insync import IB; assert IB().isConnected() is False"
exit /b %errorlevel%
