@echo off
rem Chay m365-cli tu bat ky thu muc nao (thu muc hien tai = repo lam viec)
setlocal
set "PYTHONPATH=%~dp0;%PYTHONPATH%"
set "PYTHONUTF8=1"
if exist "%~dp0.venv\Scripts\python.exe" (
  "%~dp0.venv\Scripts\python.exe" -m m365_cli %*
) else (
  python -m m365_cli %*
)
