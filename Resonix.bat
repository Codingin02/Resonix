@echo off
set "ROOT=%~dp0"
if /i "%~1"=="--cli" (
    chcp 65001 >nul
    title Resonix CLI
    set "PY=C:\Python314\python.exe"
    if not exist "%PY%" set "PY=python"
    "%PY%" -u "%ROOT%scripts\resonix_cli.py"
    exit /b %ERRORLEVEL%
)
if exist "%ROOT%Resonix.exe" (
    start "" "%ROOT%Resonix.exe" %*
    exit /b 0
)
set "PYW=C:\Python314\pythonw.exe"
if not exist "%PYW%" set "PYW=pythonw"
start "" "%PYW%" "%ROOT%scripts\resonix_gui.py" %*
