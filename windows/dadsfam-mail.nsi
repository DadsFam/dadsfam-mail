; DadsFam Mail for Windows 11 - installer
; Installs for the signed-in Windows user only, so it never asks for an administrator password.
; Build on Linux:  makensis -DVERSION=2.1.0 -DSTAGE=/path/to/stage -DOUTFILE=DadsFam-Mail-Setup-2.1.0.exe dadsfam-mail.nsi
; DadsFam Mail updates itself by running this installer with /S (silent): it closes the app,
; replaces the program files and opens the app again.

Unicode true
Target amd64-unicode
SetCompressor /SOLID lzma
SetCompressorDictSize 64
ManifestDPIAware true
RequestExecutionLevel user

!define APPNAME "DadsFam Mail"
!ifndef VERSION
  !define VERSION "2.1.0"
!endif
!define PUBLISHER "DadsFam"
!define EXE "DadsFam Mail.exe"
!define UNINST_KEY "Software\Microsoft\Windows\CurrentVersion\Uninstall\DadsFamMail"
!define MAIL_KEY "Software\Clients\Mail\DadsFam Mail"
!define PROGID "DadsFamMail.mailto"
!ifndef STAGE
  !define STAGE "stage"
!endif
!ifndef OUTFILE
  !define OUTFILE "DadsFam-Mail-Setup-${VERSION}.exe"
!endif

Name "${APPNAME}"
Caption "Install ${APPNAME} ${VERSION}"
OutFile "${OUTFILE}"
InstallDir "$LOCALAPPDATA\Programs\${APPNAME}"
BrandingText "${APPNAME} ${VERSION}"
ShowInstDetails nevershow
ShowUninstDetails nevershow

VIProductVersion "${VERSION}.0"
VIAddVersionKey "ProductName" "${APPNAME}"
VIAddVersionKey "FileDescription" "${APPNAME} installer"
VIAddVersionKey "CompanyName" "${PUBLISHER}"
VIAddVersionKey "LegalCopyright" "${PUBLISHER}"
VIAddVersionKey "FileVersion" "${VERSION}"
VIAddVersionKey "ProductVersion" "${VERSION}"

!include "MUI2.nsh"
!include "LogicLib.nsh"

!define MUI_ICON "dadsfam-mail.ico"
!define MUI_UNICON "dadsfam-mail.ico"
!define MUI_WELCOMEFINISHPAGE_BITMAP "welcome.bmp"
!define MUI_UNWELCOMEFINISHPAGE_BITMAP "welcome.bmp"
!define MUI_ABORTWARNING
!define MUI_ABORTWARNING_TEXT "Stop installing ${APPNAME}?"

!define MUI_WELCOMEPAGE_TITLE "Install ${APPNAME}"
!define MUI_WELCOMEPAGE_TEXT "This puts ${APPNAME} ${VERSION} on this computer, for your Windows account.$\r$\n$\r$\nIt doesn't need an administrator password and doesn't change your other email programs.$\r$\n$\r$\nIf ${APPNAME} is open, it closes by itself while it installs.$\r$\n$\r$\nPress Install to start."
!define MUI_PAGE_CUSTOMFUNCTION_SHOW WelcomeShow
!insertmacro MUI_PAGE_WELCOME
!insertmacro MUI_PAGE_INSTFILES
!define MUI_FINISHPAGE_TITLE "${APPNAME} is installed"
!define MUI_FINISHPAGE_TEXT "You'll find it in the Start menu and on your desktop.$\r$\n$\r$\nTo add your mailboxes, open it and press Add a mailbox."
!define MUI_FINISHPAGE_RUN
!define MUI_FINISHPAGE_RUN_TEXT "Open ${APPNAME} now"
!define MUI_FINISHPAGE_RUN_FUNCTION OpenApp
!insertmacro MUI_PAGE_FINISH

!define MUI_WELCOMEPAGE_TITLE "Remove ${APPNAME}"
!define MUI_WELCOMEPAGE_TEXT "This takes ${APPNAME} off this computer.$\r$\n$\r$\nYour email stays safe on your mail servers (Gmail, Outlook, your own hosting), so nothing is lost there.$\r$\n$\r$\nPress Uninstall to go on."
!insertmacro MUI_UNPAGE_WELCOME
!insertmacro MUI_UNPAGE_INSTFILES
!insertmacro MUI_UNPAGE_FINISH

!insertmacro MUI_LANGUAGE "English"

Function WelcomeShow
  ; the welcome page's Next button installs straight away
  GetDlgItem $0 $HWNDPARENT 1
  SendMessage $0 ${WM_SETTEXT} 0 "STR:&Install"
FunctionEnd

Function OpenApp
  Exec '"$INSTDIR\${EXE}"'
FunctionEnd

!macro CloseRunningApp
  ; ask a running copy to close itself, then make sure it is gone
  ${If} ${FileExists} "$INSTDIR\${EXE}"
    ExecWait '"$INSTDIR\${EXE}" --quit'
    Sleep 2500
  ${EndIf}
  nsExec::Exec 'taskkill /IM "${EXE}" /F'
  Pop $0
  ${If} $0 == 0
    ; we closed it ourselves, so it must not count as a crash (that would turn on safe drawing)
    Delete "$APPDATA\DadsFam Mail\drawing-trial"
  ${EndIf}
  Sleep 500
  ; Versions up to 1.7.0 left a helper running (gdbus.exe) that goes by itself a few seconds after the app. Its files
  ; can't be replaced before that, and other programs may be using it, so it isn't closed by force.
  StrCpy $1 0
  ${DoWhile} $1 < 40
    ClearErrors
    Delete "$INSTDIR\Library\bin\gdbus.exe"
    ${IfNot} ${Errors}
      ${ExitDo}
    ${EndIf}
    IntOp $1 $1 + 1
    Sleep 250
  ${Loop}
!macroend

; A file that's still in use can't be overwritten, but Windows lets it be moved out of the way.
!macro MoveAway WHERE
  FindFirst $2 $3 "${WHERE}\*.*"
  ${DoWhile} $3 != ""
    ${If} $3 != "."
    ${AndIf} $3 != ".."
    ${AndIfNot} ${FileExists} "${WHERE}\$3\*.*"
      CreateDirectory "$INSTDIR\old"
      GetTempFileName $4 "$INSTDIR\old"
      Delete "$4"
      Rename "${WHERE}\$3" "$4"
    ${EndIf}
    FindNext $2 $3
  ${Loop}
  FindClose $2
!macroend

Section "Install"
  SetShellVarContext current
  SetDetailsPrint textonly
  DetailPrint "Closing ${APPNAME} if it's open…"
  !insertmacro CloseRunningApp

  DetailPrint "Copying ${APPNAME}…"
  SetDetailsPrint none
  ; an update replaces the program files completely; your settings and mail are kept elsewhere
  RMDir /r "$INSTDIR\old"
  RMDir /r "$INSTDIR\app"
  RMDir /r "$INSTDIR\lib"
  RMDir /r "$INSTDIR\Library"
  !insertmacro MoveAway "$INSTDIR\Library\bin"
  SetOutPath "$INSTDIR"
  File /r "${STAGE}\*.*"
  WriteUninstaller "$INSTDIR\Uninstall ${APPNAME}.exe"

  SetDetailsPrint textonly
  DetailPrint "Adding the shortcuts…"
  SetDetailsPrint none
  SetOutPath "$INSTDIR"
  CreateShortcut "$SMPROGRAMS\${APPNAME}.lnk" "$INSTDIR\${EXE}" "" "$INSTDIR\${EXE}" 0 SW_SHOWNORMAL "" "Read and write your email"
  CreateShortcut "$DESKTOP\${APPNAME}.lnk" "$INSTDIR\${EXE}" "" "$INSTDIR\${EXE}" 0 SW_SHOWNORMAL "" "Read and write your email"
  CreateShortcut "$SMPROGRAMS\${APPNAME} (safe drawing).lnk" "$INSTDIR\${EXE}" "--safe-drawing" "$INSTDIR\${EXE}" 0 SW_SHOWNORMAL "" "Start DadsFam Mail without the graphics card, if the window looks wrong"

  ; shown in Settings > Apps > Installed apps, where it can be removed
  WriteRegStr HKCU "${UNINST_KEY}" "DisplayName" "${APPNAME}"
  WriteRegStr HKCU "${UNINST_KEY}" "DisplayVersion" "${VERSION}"
  WriteRegStr HKCU "${UNINST_KEY}" "Publisher" "${PUBLISHER}"
  WriteRegStr HKCU "${UNINST_KEY}" "URLInfoAbout" "https://dadsfam.co.za"
  WriteRegStr HKCU "${UNINST_KEY}" "DisplayIcon" "$INSTDIR\${EXE}"
  WriteRegStr HKCU "${UNINST_KEY}" "InstallLocation" "$INSTDIR"
  WriteRegStr HKCU "${UNINST_KEY}" "UninstallString" '"$INSTDIR\Uninstall ${APPNAME}.exe"'
  WriteRegStr HKCU "${UNINST_KEY}" "QuietUninstallString" '"$INSTDIR\Uninstall ${APPNAME}.exe" /S'
  WriteRegDWORD HKCU "${UNINST_KEY}" "NoModify" 1
  WriteRegDWORD HKCU "${UNINST_KEY}" "NoRepair" 1
  WriteRegDWORD HKCU "${UNINST_KEY}" "EstimatedSize" 175000

  ; lets Windows offer DadsFam Mail for email links (Settings > Apps > Default apps). It doesn't
  ; change which email app you use; you choose that there yourself.
  WriteRegStr HKCU "Software\Classes\${PROGID}" "" "Email link"
  WriteRegStr HKCU "Software\Classes\${PROGID}" "URL Protocol" ""
  WriteRegStr HKCU "Software\Classes\${PROGID}\DefaultIcon" "" "$INSTDIR\${EXE},0"
  WriteRegStr HKCU "Software\Classes\${PROGID}\shell\open\command" "" '"$INSTDIR\${EXE}" "%1"'
  WriteRegStr HKCU "${MAIL_KEY}" "" "${APPNAME}"
  WriteRegStr HKCU "${MAIL_KEY}\Capabilities" "ApplicationName" "${APPNAME}"
  WriteRegStr HKCU "${MAIL_KEY}\Capabilities" "ApplicationDescription" "Your own private email app for all your mailboxes."
  WriteRegStr HKCU "${MAIL_KEY}\Capabilities" "ApplicationIcon" "$INSTDIR\${EXE},0"
  WriteRegStr HKCU "${MAIL_KEY}\Capabilities\URLAssociations" "mailto" "${PROGID}"
  WriteRegStr HKCU "${MAIL_KEY}\shell\open\command" "" '"$INSTDIR\${EXE}"'
  WriteRegStr HKCU "Software\RegisteredApplications" "${APPNAME}" "${MAIL_KEY}\Capabilities"
  SetDetailsPrint textonly
  DetailPrint "Done"
SectionEnd

Function .onInstSuccess
  ; after a silent update, start it again
  ${If} ${Silent}
    Exec '"$INSTDIR\${EXE}"'
  ${EndIf}
FunctionEnd

Section "Uninstall"
  SetShellVarContext current
  !insertmacro CloseRunningApp

  MessageBox MB_YESNO|MB_ICONQUESTION|MB_DEFBUTTON2 "Also remove your ${APPNAME} settings and saved passwords from this computer?$\r$\n$\r$\nChoose No if you might install ${APPNAME} again: your mailboxes will still be set up.$\r$\nChoose Yes to remove everything. Your email itself stays on your mail servers." /SD IDNO IDNO keep
    ${If} ${FileExists} "$INSTDIR\${EXE}"
      ExecWait '"$INSTDIR\${EXE}" --wipe-secrets'
    ${EndIf}
    RMDir /r "$APPDATA\${APPNAME}"
    RMDir /r "$LOCALAPPDATA\${APPNAME}"
  keep:

  Delete "$SMPROGRAMS\${APPNAME}.lnk"
  Delete "$DESKTOP\${APPNAME}.lnk"
  Delete "$SMPROGRAMS\${APPNAME} (safe drawing).lnk"
  DeleteRegValue HKCU "Software\Microsoft\Windows\CurrentVersion\Run" "${APPNAME}"
  DeleteRegKey HKCU "${UNINST_KEY}"
  DeleteRegKey HKCU "Software\Classes\${PROGID}"
  DeleteRegKey HKCU "${MAIL_KEY}"
  DeleteRegValue HKCU "Software\RegisteredApplications" "${APPNAME}"

  ; only ever remove our own folder
  ${If} ${FileExists} "$INSTDIR\${EXE}"
    RMDir /r "$INSTDIR\app"
    RMDir /r "$INSTDIR\lib"
    RMDir /r "$INSTDIR\Library"
    RMDir /r "$INSTDIR\licenses"
    RMDir /r "$INSTDIR\old"
    Delete "$INSTDIR\*.dll"
    Delete "$INSTDIR\*._pth"
    Delete "$INSTDIR\${EXE}"
  ${EndIf}
  Delete "$INSTDIR\Uninstall ${APPNAME}.exe"
  RMDir "$INSTDIR"
SectionEnd
