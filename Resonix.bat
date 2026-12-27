@echo off
chcp 65001 >nul
title Resonix
set "ROOT=%~dp0"
set "PY=C:\Python314\python.exe"
if not exist "%PY%" set "PY=python"
"%PY%" -u "%ROOT%scripts\resonix_cli.py"
