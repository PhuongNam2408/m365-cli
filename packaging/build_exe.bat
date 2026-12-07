@echo off
rem Dong goi m365-cli thanh dist\m365-cli\m365-cli.exe (thu muc onedir, chay khong can cai Python).
rem Chay tu bat ky dau: script tu chuyen ve thu muc goc cua repo. Ma thoat = ma thoat cua PyInstaller.
rem Python dung de build: %M365_PYTHON% neu co, neu khong thi .venv\Scripts\python.exe cua repo, neu khong thi python.
rem Khong dung launcher "py" (no co the chon ban Python khong co Playwright). Ma thoat 3 = thieu Playwright.
setlocal
cd /d "%~dp0.."
set "PYX=%M365_PYTHON%"
if not defined PYX if exist "%~dp0..\.venv\Scripts\python.exe" set "PYX=%~dp0..\.venv\Scripts\python.exe"
if not defined PYX set "PYX=python"
echo Dung Python: %PYX%
"%PYX%" -c "import playwright.sync_api"
if errorlevel 1 (
    echo LOI: Playwright chua duoc cai trong %PYX%; cai bang: "%PYX%" -m pip install playwright
    exit /b 3
)
"%PYX%" -m pip install --upgrade pyinstaller
if errorlevel 1 exit /b %errorlevel%
"%PYX%" -m PyInstaller --noconfirm packaging\m365-cli.spec
set "RC=%errorlevel%"
if "%RC%"=="0" echo.& echo Da tao: %CD%\dist\m365-cli\m365-cli.exe
exit /b %RC%
