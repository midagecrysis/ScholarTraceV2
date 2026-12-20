@echo off
cd /d "%~dp0"
set "PYTHONUTF8=1"
set "PY=%~dp0..\..\work\scholartrace-conda\python.exe"
if not exist "%PY%" set "PY=python"
"%PY%" app.py
if errorlevel 1 pause
