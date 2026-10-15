; NSIS Installer Script for WVM Fleet Monitor Application
; Compile with: "C:\Program Files (x86)\NSIS\makensis.exe" packaging\nsis_installers\installer_fleet_monitor.nsi

!include "MUI2.nsh"
!include "x64.nsh"

; ===============================================
; INSTALLER CONFIGURATION
; ===============================================

!ifndef VERSION
  !define VERSION "1.0"
!endif

Name "WVM Fleet Monitor"
OutFile "..\..\WVM_FleetMonitor_Installer_v${VERSION}.exe"
InstallDir "$PROGRAMFILES\WVM_FleetMonitor"
RequestExecutionLevel admin

; MUI Settings
!define MUI_ICON "..\..\assets\fleet_monitoring_logo.ico"
!define MUI_UNICON "..\..\assets\fleet_monitoring_logo.ico"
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
    
    ; Extract all files from dist\WVM_FleetMonitor folder
    File /r "..\..\dist\WVM_FleetMonitor\*.*"
    
    ; Create Start Menu shortcuts
    CreateDirectory "$SMPROGRAMS\WVM Fleet Monitor"
    CreateShortCut "$SMPROGRAMS\WVM Fleet Monitor\WVM Fleet Monitor.lnk" "$INSTDIR\WVM_FleetMonitor.exe" "" "$INSTDIR\_internal\fleet_monitoring_logo.ico" 0
    CreateShortCut "$SMPROGRAMS\WVM Fleet Monitor\Uninstall.lnk" "$INSTDIR\Uninstall.exe"
    
    ; Create Desktop shortcut
    CreateShortCut "$DESKTOP\WVM Fleet Monitor.lnk" "$INSTDIR\WVM_FleetMonitor.exe" "" "$INSTDIR\_internal\fleet_monitoring_logo.ico" 0
    
    ; Create uninstaller
    WriteUninstaller "$INSTDIR\Uninstall.exe"
    
    ; Registry entries (for Add/Remove Programs)
    WriteRegStr HKLM "Software\Microsoft\Windows\CurrentVersion\Uninstall\WVM_FleetMonitor" "DisplayName" "WVM Fleet Monitor"
    WriteRegStr HKLM "Software\Microsoft\Windows\CurrentVersion\Uninstall\WVM_FleetMonitor" "UninstallString" "$INSTDIR\Uninstall.exe"
    WriteRegStr HKLM "Software\Microsoft\Windows\CurrentVersion\Uninstall\WVM_FleetMonitor" "DisplayVersion" "${VERSION}"
    WriteRegStr HKLM "Software\Microsoft\Windows\CurrentVersion\Uninstall\WVM_FleetMonitor" "Publisher" "Vibration Monitoring"
SectionEnd

Section "Configure Firewall"
    ; Extract firewall script to temp location
    SetOutPath "$TEMP"
    File "..\firewall_rules\setup_firewall_fleet.ps1"
    
    ; Run PowerShell script to add firewall rules
    DetailPrint "Configuring firewall rules..."
    nsExec::ExecToLog 'powershell -ExecutionPolicy Bypass -File "$TEMP\setup_firewall_fleet.ps1" -Action add'
    Pop $0
    
    ${If} $0 == 0
        DetailPrint "Firewall rules added successfully!"
    ${Else}
        DetailPrint "Warning: Firewall configuration may have failed. You can run setup_firewall_fleet.ps1 manually."
    ${EndIf}
SectionEnd

; ===============================================
; UNINSTALLER
; ===============================================

Section "Uninstall"
    ; Remove firewall rules
    DetailPrint "Removing firewall rules..."
    nsExec::ExecToLog 'powershell -ExecutionPolicy Bypass -File "$TEMP\setup_firewall_fleet.ps1" -Action remove'
    Pop $0
    
    ; Remove shortcuts
    Delete "$SMPROGRAMS\WVM Fleet Monitor\WVM Fleet Monitor.lnk"
    Delete "$SMPROGRAMS\WVM Fleet Monitor\Uninstall.lnk"
    RMDir "$SMPROGRAMS\WVM Fleet Monitor"
    Delete "$DESKTOP\WVM Fleet Monitor.lnk"
    
    ; Remove application files
    RMDir /r "$INSTDIR"
    
    ; Remove registry entries
    DeleteRegKey HKLM "Software\Microsoft\Windows\CurrentVersion\Uninstall\WVM_FleetMonitor"
SectionEnd
