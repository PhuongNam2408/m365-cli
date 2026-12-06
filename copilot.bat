@echo off
rem Chay copilot-cli tu bat ky thu muc nao (thu muc hien tai = repo lam viec)
setlocal
set "PYTHONPATH=%~dp0;%PYTHONPATH%"
set "PYTHONUTF8=1"
if exist "%~dp0.venv\Scripts\python.exe" (
  "%~dp0.venv\Scripts\python.exe" -m copilot_cli %*
) else (
  python -m copilot_cli %*
)
