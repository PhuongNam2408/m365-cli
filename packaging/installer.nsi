; m365-cli — bộ cài cho Windows (NSIS 3, Unicode). Cài theo người dùng: không cần quyền admin.
; Build (cần thư mục dist\m365-cli từ packaging\build_exe.bat):
;   makensis -DVERSION=1.0.0 -DDIST=..\dist\m365-cli packaging\installer.nsi
; Kết quả: dist\m365-cli-setup-<VERSION>.exe
Unicode true
ManifestDPIAware true
RequestExecutionLevel user
SetCompressor /SOLID lzma

!ifndef VERSION
  !define VERSION "1.0.0"
!endif
!ifndef DIST
  !define DIST "..\dist\m365-cli"
!endif
!define APP "m365-cli"
!define UNINST_KEY "Software\Microsoft\Windows\CurrentVersion\Uninstall\${APP}"

Name "${APP} ${VERSION}"
OutFile "..\dist\${APP}-setup-${VERSION}.exe"
InstallDir "$LOCALAPPDATA\Programs\${APP}"
InstallDirRegKey HKCU "Software\${APP}" "InstallDir"
BrandingText "${APP} ${VERSION}"

VIProductVersion "${VERSION}.0"
VIAddVersionKey "ProductName" "${APP}"
VIAddVersionKey "FileDescription" "${APP} setup"
VIAddVersionKey "FileVersion" "${VERSION}"
VIAddVersionKey "ProductVersion" "${VERSION}"
VIAddVersionKey "LegalCopyright" "PhuongNam2408"

!include "MUI2.nsh"
!include "LogicLib.nsh"
!include "WinMessages.nsh"

!define MUI_ABORTWARNING
!define MUI_WELCOMEPAGE_TITLE "Cài đặt ${APP} ${VERSION}"
!define MUI_WELCOMEPAGE_TEXT "m365-cli là trợ lý lập trình chạy trong terminal (giống Claude Code), dùng Microsoft 365 Copilot qua Microsoft Edge.$\r$\n$\r$\nBộ cài chép chương trình vào thư mục của bạn (không cần quyền admin), thêm vào PATH và tạo lối tắt trong Start Menu.$\r$\n$\r$\nCần có: Windows 10/11, Microsoft Edge, tài khoản Microsoft 365 có Copilot."
!define MUI_FINISHPAGE_TITLE "Đã cài xong ${APP}"
!define MUI_FINISHPAGE_TEXT "Mở một cửa sổ terminal MỚI rồi gõ:$\r$\n$\r$\n    m365-cli login    (lần đầu: đăng nhập Copilot trong Edge)$\r$\n    m365-cli          (trong thư mục dự án của bạn)$\r$\n$\r$\nDữ liệu (phiên, bộ nhớ, log) nằm ở %USERPROFILE%\.m365 và được giữ lại khi gỡ cài đặt."
!define MUI_FINISHPAGE_RUN
!define MUI_FINISHPAGE_RUN_TEXT "Đăng nhập Copilot ngay (m365-cli login)"
!define MUI_FINISHPAGE_RUN_FUNCTION RunLogin

!insertmacro MUI_PAGE_WELCOME
!insertmacro MUI_PAGE_DIRECTORY
!insertmacro MUI_PAGE_INSTFILES
!insertmacro MUI_PAGE_FINISH
!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES
!insertmacro MUI_LANGUAGE "Vietnamese"

Function RunLogin
  Exec '"$SYSDIR\cmd.exe" /k ""$INSTDIR\m365-cli.exe" login"'
FunctionEnd

; --- user PATH ---------------------------------------------------------------------------------------
; Edited by PowerShell (no 1024-char string limit like NSIS; keeps REG_EXPAND_SZ and unexpanded %VARS%).
; -Command is not subject to the script execution policy.
!define PS `"$SYSDIR\WindowsPowerShell\v1.0\powershell.exe" -NoProfile -NonInteractive -Command`
!define PS_OPEN "$$k=[Microsoft.Win32.Registry]::CurrentUser.OpenSubKey('Environment',$$true); $$p=[string]$$k.GetValue('Path','','DoNotExpandEnvironmentNames'); $$d='$INSTDIR'; $$a=@($$p.Split(';') | Where-Object { $$_ -ne '' });"

Section "m365-cli" SecMain
  SectionIn RO
  ; a running m365-cli.exe would lock its files
  nsExec::ExecToStack '"$SYSDIR\cmd.exe" /c tasklist /FI "IMAGENAME eq m365-cli.exe" | find /I "m365-cli.exe"'
  Pop $0
  ${If} $0 == 0
    MessageBox MB_OKCANCEL|MB_ICONEXCLAMATION "m365-cli đang chạy. Hãy đóng mọi cửa sổ m365-cli rồi bấm OK." IDOK +2
    Abort
  ${EndIf}

  SetOutPath "$INSTDIR"
  RMDir /r "$INSTDIR\_internal"        ; an upgrade must not keep files of the old version
  File "${DIST}\m365-cli.exe"
  File /r "${DIST}\_internal"
  SetOverwrite off
  File "/oname=config.json" "${DIST}\_internal\config.example.json"
  SetOverwrite on

  WriteUninstaller "$INSTDIR\uninstall.exe"
  WriteRegStr HKCU "Software\${APP}" "InstallDir" "$INSTDIR"
  WriteRegStr HKCU "${UNINST_KEY}" "DisplayName" "${APP}"
  WriteRegStr HKCU "${UNINST_KEY}" "DisplayVersion" "${VERSION}"
  WriteRegStr HKCU "${UNINST_KEY}" "Publisher" "PhuongNam2408"
  WriteRegStr HKCU "${UNINST_KEY}" "DisplayIcon" "$INSTDIR\m365-cli.exe"
  WriteRegStr HKCU "${UNINST_KEY}" "InstallLocation" "$INSTDIR"
  WriteRegStr HKCU "${UNINST_KEY}" "UninstallString" '"$INSTDIR\uninstall.exe"'
  WriteRegStr HKCU "${UNINST_KEY}" "URLInfoAbout" "https://github.com/PhuongNam2408/m365_cli"
  WriteRegDWORD HKCU "${UNINST_KEY}" "NoModify" 1
  WriteRegDWORD HKCU "${UNINST_KEY}" "NoRepair" 1

  ; command "m365-cli" in every new terminal: the install dir goes on the user PATH
  nsExec::ExecToLog `${PS} "${PS_OPEN} if ($$a -notcontains $$d) { $$k.SetValue('Path', (($$a + $$d) -join ';'), 'ExpandString') }; exit 0"`
  Pop $0
  ${If} $0 != 0
    MessageBox MB_OK|MB_ICONEXCLAMATION "Không thêm được $INSTDIR vào PATH (mã $0).$\r$\nHãy tự thêm thư mục này vào biến môi trường Path của tài khoản."
  ${Else}
    SendMessage ${HWND_BROADCAST} ${WM_SETTINGCHANGE} 0 "STR:Environment" /TIMEOUT=5000
  ${EndIf}

  ; Start Menu
  CreateDirectory "$SMPROGRAMS\${APP}"
  SetOutPath "$PROFILE"
  CreateShortcut "$SMPROGRAMS\${APP}\m365-cli (terminal).lnk" "$SYSDIR\cmd.exe" '/k echo m365-cli: cd vao thu muc du an cua ban, roi go  m365-cli' "$INSTDIR\m365-cli.exe" 0
  CreateShortcut "$SMPROGRAMS\${APP}\m365-cli login (đăng nhập Copilot).lnk" "$SYSDIR\cmd.exe" '/k ""$INSTDIR\m365-cli.exe" login"' "$INSTDIR\m365-cli.exe" 0
  CreateShortcut "$SMPROGRAMS\${APP}\Gỡ cài đặt m365-cli.lnk" "$INSTDIR\uninstall.exe"
SectionEnd

Section "Uninstall"
  nsExec::ExecToLog `${PS} "${PS_OPEN} if ($$a -contains $$d) { $$k.SetValue('Path', (($$a | Where-Object { $$_ -ne $$d }) -join ';'), 'ExpandString') }; exit 0"`
  Pop $0
  SendMessage ${HWND_BROADCAST} ${WM_SETTINGCHANGE} 0 "STR:Environment" /TIMEOUT=5000

  Delete "$SMPROGRAMS\${APP}\*.lnk"
  RMDir "$SMPROGRAMS\${APP}"
  RMDir /r "$INSTDIR\_internal"
  Delete "$INSTDIR\m365-cli.exe"
  Delete "$INSTDIR\config.json"
  Delete "$INSTDIR\uninstall.exe"
  RMDir "$INSTDIR"
  DeleteRegKey HKCU "${UNINST_KEY}"
  DeleteRegKey HKCU "Software\${APP}"
SectionEnd
