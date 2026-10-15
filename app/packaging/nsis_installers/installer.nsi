; NSIS Installer Script for WVM Application
; Compile with: "C:\Program Files (x86)\NSIS\makensis.exe" packaging\nsis_installers\installer.nsi

!include "MUI2.nsh"
!include "x64.nsh"

; ===============================================
; INSTALLER CONFIGURATION
; ===============================================

!ifndef VERSION
  !define VERSION "0.9"
!endif

Name "Wireless Vibration Monitor (WVM)"
OutFile "..\..\WVM_Installer_v${VERSION}.exe"
InstallDir "$PROGRAMFILES\WVM"
RequestExecutionLevel admin

; MUI Settings
!define MUI_ICON "..\..\assets\vibration_streaming_logo.ico"
!define MUI_UNICON "..\..\assets\vibration_streaming_logo.ico"
!insertmacro MUI_PAGE_WELCOME
!insertmacro MUI_PAGE_DIRECTORY
!insertmacro MUI_PAGE_INSTFILES
!insertmacro MUI_PAGE_FINISH

!insertmacro MUI_LANGUAGE "English"

; ===============================================
; INSTALLER SECTIONS
; ===============================================

Section "Install Application"
    SetOutPath "$INSTDIR"
    
    ; Extract all files from dist\WVM folder
    File /r "..\..\dist\WVM\*.*"
    
    ; Create Start Menu shortcuts
    CreateDirectory "$SMPROGRAMS\WVM"
    CreateShortCut "$SMPROGRAMS\WVM\WVM.lnk" "$INSTDIR\WVM.exe" "" "$INSTDIR\_internal\vibration_streaming_logo.ico" 0
    CreateShortCut "$SMPROGRAMS\WVM\Uninstall.lnk" "$INSTDIR\Uninstall.exe"
    
    ; Create Desktop shortcut
    CreateShortCut "$DESKTOP\WVM.lnk" "$INSTDIR\WVM.exe" "" "$INSTDIR\_internal\vibration_streaming_logo.ico" 0
    
    ; Create uninstaller
    WriteUninstaller "$INSTDIR\Uninstall.exe"
    
    ; Registry entries (for Add/Remove Programs)
    WriteRegStr HKLM "Software\Microsoft\Windows\CurrentVersion\Uninstall\WVM" "DisplayName" "Wireless Vibration Monitor"
    WriteRegStr HKLM "Software\Microsoft\Windows\CurrentVersion\Uninstall\WVM" "UninstallString" "$INSTDIR\Uninstall.exe"
    WriteRegStr HKLM "Software\Microsoft\Windows\CurrentVersion\Uninstall\WVM" "DisplayVersion" "${VERSION}"
    WriteRegStr HKLM "Software\Microsoft\Windows\CurrentVersion\Uninstall\WVM" "Publisher" "Vibration Monitoring"
SectionEnd

Section "Configure Firewall"
    ; Extract firewall script to temp location
    SetOutPath "$TEMP"
    File "..\firewall_rules\setup_firewall.ps1"
    
    ; Run PowerShell script to add firewall rules
    DetailPrint "Configuring firewall rules..."
    nsExec::ExecToLog 'powershell -ExecutionPolicy Bypass -File "$TEMP\setup_firewall.ps1" -Action add'
    Pop $0
    
    ${If} $0 == 0
        DetailPrint "Firewall rules added successfully!"
    ${Else}
        DetailPrint "Warning: Firewall configuration may have failed. You can run setup_firewall.ps1 manually."
    ${EndIf}
SectionEnd

; ===============================================
; UNINSTALLER
; ===============================================

Section "Uninstall"
    ; Remove firewall rules
    DetailPrint "Removing firewall rules..."
    nsExec::ExecToLog 'powershell -ExecutionPolicy Bypass -File "$TEMP\setup_firewall.ps1" -Action remove'
    
    ; Remove shortcuts
    Delete "$SMPROGRAMS\WVM\WVM.lnk"
    Delete "$SMPROGRAMS\WVM\Uninstall.lnk"
    RMDir "$SMPROGRAMS\WVM"
    Delete "$DESKTOP\WVM.lnk"
    
    ; Remove application files
    RMDir /r "$INSTDIR"
    
    ; Remove registry entries
    DeleteRegKey HKLM "Software\Microsoft\Windows\CurrentVersion\Uninstall\WVM"
SectionEnd
