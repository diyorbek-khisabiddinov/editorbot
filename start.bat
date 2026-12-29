@echo off
rem Starts the bot through run.py, which restarts it after /update, /restart or a crash.
rem Double-click it or run start.bat in a terminal. Stop with Ctrl+C.
cd /d "%~dp0"
set "PY=python"
where python >nul 2>nul || set "PY=py"
if exist "venv\Scripts\python.exe" set "PY=venv\Scripts\python.exe"
if exist ".venv\Scripts\python.exe" set "PY=.venv\Scripts\python.exe"
"%PY%" run.py %*
if not defined EDITORBOT_AUTOSTART pause
