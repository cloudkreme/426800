Unicode true
!include "MUI2.nsh"

Name "426800"
OutFile "${INSTALLER}"
InstallDir "$LOCALAPPDATA\Programs\426800"
RequestExecutionLevel user
SetCompressor zlib
VIProductVersion "1.0.0.0"
VIAddVersionKey /LANG=1033 "ProductName" "426800"
VIAddVersionKey /LANG=1033 "LegalCopyright" "426800"
VIAddVersionKey /LANG=1033 "FileDescription" "Installer 426800"
VIAddVersionKey /LANG=1033 "FileVersion" "${VERSION}"
VIAddVersionKey /LANG=1033 "ProductVersion" "${VERSION}"

!define MUI_ABORTWARNING
!define MUI_FINISHPAGE_RUN "$INSTDIR\426800.exe"
!define MUI_FINISHPAGE_RUN_TEXT "Buka 426800"
!insertmacro MUI_PAGE_WELCOME
!insertmacro MUI_PAGE_INSTFILES
!insertmacro MUI_PAGE_FINISH
!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES
!insertmacro MUI_LANGUAGE "Indonesian"

!define UNINSTALL_KEY "Software\Microsoft\Windows\CurrentVersion\Uninstall\426800"

Section "426800"
  SetShellVarContext current
  SetOutPath "$INSTDIR"
  SetOverwrite on
  File /r "${STAGE}/*"
  WriteUninstaller "$INSTDIR\Uninstall.exe"
  CreateShortCut "$SMPROGRAMS\426800.lnk" "$INSTDIR\426800.exe"
  WriteRegStr HKCU "${UNINSTALL_KEY}" "DisplayName" "426800"
  WriteRegStr HKCU "${UNINSTALL_KEY}" "DisplayVersion" "${VERSION}"
  WriteRegStr HKCU "${UNINSTALL_KEY}" "InstallLocation" "$INSTDIR"
  WriteRegStr HKCU "${UNINSTALL_KEY}" "DisplayIcon" "$INSTDIR\426800.exe"
  WriteRegStr HKCU "${UNINSTALL_KEY}" "UninstallString" '"$INSTDIR\Uninstall.exe"'
  WriteRegDWORD HKCU "${UNINSTALL_KEY}" "NoModify" 1
  WriteRegDWORD HKCU "${UNINSTALL_KEY}" "NoRepair" 1
SectionEnd

Section "Uninstall"
  SetShellVarContext current
  Delete "$SMPROGRAMS\426800.lnk"
  DeleteRegKey HKCU "${UNINSTALL_KEY}"
  RMDir /r "$INSTDIR"
SectionEnd
