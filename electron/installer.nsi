Unicode true
RequestExecutionLevel user
ManifestDPIAware true
Name "HXScope"
OutFile "${OUTPUT}"
InstallDir "$LOCALAPPDATA\Programs\HXScope"
Icon "${ICONFILE}"
UninstallIcon "${ICONFILE}"
SetCompressor /SOLID zlib
VIProductVersion "${VERSION}.0"
VIAddVersionKey "ProductName" "HXScope"
VIAddVersionKey "FileDescription" "HXScope Setup"
VIAddVersionKey "FileVersion" "${VERSION}"
VIAddVersionKey "ProductVersion" "${VERSION}"
VIAddVersionKey "LegalCopyright" "HXScope contributors"

!include "MUI2.nsh"
!include "FileFunc.nsh"
!include "LogicLib.nsh"
Var UpdatePID

Function .onInit
  ${GetParameters} $0
  ClearErrors
  ${GetOptions} "$0" "/HXUPDATE=" $UpdatePID
  ${IfNot} ${Errors}
    System::Call 'kernel32::OpenProcess(i 0x100000, i 0, i $UpdatePID) p.r1'
    ${If} $1 != 0
      System::Call 'kernel32::WaitForSingleObject(p r1, i 60000) i.r2'
      System::Call 'kernel32::CloseHandle(p r1)'
      ${If} $2 != 0
        Abort
      ${EndIf}
    ${EndIf}
  ${Else}
    StrCpy $UpdatePID ""
  ${EndIf}
FunctionEnd

!define MUI_ICON "${ICONFILE}"
!define MUI_UNICON "${ICONFILE}"
!insertmacro MUI_PAGE_INSTFILES
!define MUI_FINISHPAGE_RUN "$INSTDIR\HXScope.exe"
!insertmacro MUI_PAGE_FINISH
!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES
!insertmacro MUI_LANGUAGE "English"

!define KEY "Software\Microsoft\Windows\CurrentVersion\Uninstall\HXScope"
Section
  SetOutPath "$INSTDIR"
  File /r "${SOURCE}\*"
  WriteUninstaller "$INSTDIR\Uninstall.exe"
  CreateShortCut "$SMPROGRAMS\HXScope.lnk" "$INSTDIR\HXScope.exe"
  WriteRegStr HKCU "${KEY}" "DisplayName" "HXScope"
  WriteRegStr HKCU "${KEY}" "DisplayVersion" "${VERSION}"
  WriteRegStr HKCU "${KEY}" "DisplayIcon" "$INSTDIR\HXScope.exe"
  WriteRegStr HKCU "${KEY}" "UninstallString" '"$INSTDIR\Uninstall.exe"'
  WriteRegDWORD HKCU "${KEY}" "NoModify" 1
  WriteRegDWORD HKCU "${KEY}" "NoRepair" 1
  ${If} $UpdatePID != ""
    Exec '"$INSTDIR\HXScope.exe"'
  ${EndIf}
SectionEnd

Function .onInstFailed
  ${If} $UpdatePID != ""
    MessageBox MB_ICONSTOP "Update failed. Reinstall HXScope from GitHub Releases."
  ${EndIf}
FunctionEnd

Section "Uninstall"
  Delete "$SMPROGRAMS\HXScope.lnk"
  DeleteRegKey HKCU "${KEY}"
  !include "${MANIFEST}"
  Delete "$INSTDIR\Uninstall.exe"
  RMDir "$INSTDIR"
SectionEnd
