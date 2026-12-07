@echo off
rem Dong goi m365-cli thanh dist\m365-cli\m365-cli.exe (thu muc onedir, chay khong can cai Python).
rem Chay tu bat ky dau: script tu chuyen ve thu muc goc cua repo. Ma thoat = ma thoat cua PyInstaller.
setlocal
cd /d "%~dp0.."
py -m pip install --upgrade pyinstaller
if errorlevel 1 exit /b %errorlevel%
py -m PyInstaller --noconfirm packaging\m365-cli.spec
set "RC=%errorlevel%"
if "%RC%"=="0" echo.& echo Da tao: %CD%\dist\m365-cli\m365-cli.exe
exit /b %RC%
