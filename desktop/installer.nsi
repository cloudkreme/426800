Unicode true
!include "MUI2.nsh"
!include "FileFunc.nsh"
!include "LogicLib.nsh"

Name "426800"
OutFile "${INSTALLER}"
InstallDir "$LOCALAPPDATA\Programs\426800"
RequestExecutionLevel user
SetCompressor zlib
VIProductVersion "${VERSION}.0"
VIAddVersionKey /LANG=1033 "ProductName" "426800"
VIAddVersionKey /LANG=1033 "LegalCopyright" "426800"
VIAddVersionKey /LANG=1033 "FileDescription" "Installer 426800"
VIAddVersionKey /LANG=1033 "FileVersion" "${VERSION}"
VIAddVersionKey /LANG=1033 "ProductVersion" "${VERSION}"

!define APP_EXE "$INSTDIR\versions\${VERSION}\426800.exe"
!define MUI_ICON "${ICON}"
!define MUI_ABORTWARNING
!define MUI_FINISHPAGE_RUN "${APP_EXE}"
!define MUI_FINISHPAGE_RUN_TEXT "Buka 426800"
!insertmacro MUI_PAGE_WELCOME
!insertmacro MUI_PAGE_INSTFILES
!insertmacro MUI_PAGE_FINISH
!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES
!insertmacro MUI_LANGUAGE "Indonesian"

!define UNINSTALL_KEY "Software\Microsoft\Windows\CurrentVersion\Uninstall\426800"

Function WaitForProcess
  Pop $0
  ${If} $0 == ""
    Return
  ${EndIf}
  System::Call 'kernel32::OpenProcess(i 0x00100000, i 0, i r0) p.r1'
  ${If} $1 != 0
    System::Call 'kernel32::WaitForSingleObject(p r1, i 20000) i.r2'
    System::Call 'kernel32::CloseHandle(p r1)'
    ${If} $2 == 258
      Abort
    ${EndIf}
  ${EndIf}
FunctionEnd

Function .onInit
  StrCpy $INSTDIR "$LOCALAPPDATA\Programs\426800"
  ${GetParameters} $3
  ${GetOptions} $3 "/APP_PID=" $4
  Push $4
  Call WaitForProcess
  ${GetOptions} $3 "/BRIDGE_PID=" $4
  Push $4
  Call WaitForProcess
FunctionEnd

Function .onInstSuccess
  IfSilent 0 done
  ${GetParameters} $3
  ClearErrors
  ${GetOptions} $3 "/RESTART" $4
  IfErrors done
  Exec '"${APP_EXE}"'
done:
FunctionEnd

Section "426800"
  SetShellVarContext current
  SetOutPath "$INSTDIR\versions\${VERSION}"
  SetOverwrite on
!ifdef BASE_VERSION
  IfFileExists "$INSTDIR\versions\${BASE_VERSION}\426800.exe" base_installed
  Abort "Pasang 426800 v${BASE_VERSION} sebelum menjalankan pembaruan ini."
base_installed:
  StrCpy $7 "$INSTDIR\versions\${BASE_VERSION}"
!ifdef RUNTIME_FALLBACK
  IfFileExists "$7\resources\python\Lib\logging\__init__.py" runtime_source_ready
  StrCpy $7 "$INSTDIR\versions\${RUNTIME_FALLBACK}"
runtime_source_ready:
!endif
  IfFileExists "$7\resources\python\Lib\logging\__init__.py" runtime_valid
  Abort "Runtime Bridge tidak lengkap. Pasang ulang 426800 dengan installer lengkap."
runtime_valid:
  ClearErrors
  nsExec::Exec '"$SYSDIR\robocopy.exe" "$7" "$INSTDIR\versions\${VERSION}" /E /XJ /R:1 /W:1 /XD "$7\resources\app"'
  Pop $5
  StrCmp $5 "error" copy_failed
  ${If} $5 >= 8
    Goto copy_failed
  ${EndIf}
  ClearErrors
  nsExec::Exec '"$INSTDIR\versions\${VERSION}\resources\python\python.exe" -I -B -c "import asyncio, logging, easyocr, websockets"'
  Pop $5
  StrCmp $5 "error" copy_failed
  ${If} $5 != 0
    Goto copy_failed
  ${EndIf}
  Goto copy_ready
copy_failed:
  Abort "Runtime Bridge gagal diverifikasi. Versi yang terpasang masih tersedia."
copy_ready:
!endif
  File /r "${STAGE}\*"
  WriteUninstaller "$INSTDIR\Uninstall.exe"
  CreateShortCut "$SMPROGRAMS\426800.lnk" "${APP_EXE}" "" "$INSTDIR\versions\${VERSION}\resources\app\426800.ico"
  WriteRegStr HKCU "${UNINSTALL_KEY}" "DisplayName" "426800"
  WriteRegStr HKCU "${UNINSTALL_KEY}" "DisplayVersion" "${VERSION}"
  WriteRegStr HKCU "${UNINSTALL_KEY}" "InstallLocation" "$INSTDIR"
  WriteRegStr HKCU "${UNINSTALL_KEY}" "DisplayIcon" "${APP_EXE}"
  WriteRegStr HKCU "${UNINSTALL_KEY}" "UninstallString" '"$INSTDIR\Uninstall.exe"'
  WriteRegDWORD HKCU "${UNINSTALL_KEY}" "NoModify" 1
  WriteRegDWORD HKCU "${UNINSTALL_KEY}" "NoRepair" 1
  WriteRegStr HKCU "Software\Classes\.426800patch" "" "426800.Patch"
  WriteRegStr HKCU "Software\Classes\426800.Patch" "" "Pembaruan 426800"
  WriteRegStr HKCU "Software\Classes\426800.Patch\shell\open\command" "" '"${APP_EXE}" --open-patch "%1"'
!ifdef BASE_VERSION
  ClearErrors
  FileOpen $6 "$INSTDIR\versions\${VERSION}\resources\app\update-complete.txt" w
  IfErrors no_receipt
  FileWrite $6 "${VERSION}"
  FileClose $6
no_receipt:
!endif
SectionEnd

Function un.onInit
  StrCpy $INSTDIR "$LOCALAPPDATA\Programs\426800"
FunctionEnd

Section "Uninstall"
  SetShellVarContext current
  Delete "$SMPROGRAMS\426800.lnk"
  DeleteRegKey HKCU "${UNINSTALL_KEY}"
  ReadRegStr $0 HKCU "Software\Classes\.426800patch" ""
  ${If} $0 == "426800.Patch"
    DeleteRegKey HKCU "Software\Classes\.426800patch"
  ${EndIf}
  DeleteRegKey HKCU "Software\Classes\426800.Patch"
  RMDir /r "$INSTDIR"
SectionEnd
