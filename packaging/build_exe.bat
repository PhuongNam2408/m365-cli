@echo off
rem Dong goi copilot-cli thanh dist\copilot\copilot.exe (thu muc onedir, chay khong can cai Python).
rem Chay tu bat ky dau: script tu chuyen ve thu muc goc cua repo. Ma thoat = ma thoat cua PyInstaller.
setlocal
cd /d "%~dp0.."
py -m pip install --upgrade pyinstaller
if errorlevel 1 exit /b %errorlevel%
py -m PyInstaller --noconfirm packaging\copilot.spec
set "RC=%errorlevel%"
if "%RC%"=="0" echo.& echo Da tao: %CD%\dist\copilot\copilot.exe
exit /b %RC%
