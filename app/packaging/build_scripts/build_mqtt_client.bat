@echo off
cd /d "%~dp0\..\.."
REM Complete build script for WVM Fleet Monitor (MQTT Test Client)
REM This script will build the executable using PyInstaller

setlocal enabledelayedexpansion

echo.
echo ================================================
echo WVM Fleet Monitor - Build Script
echo ================================================
echo.

REM Detect Python / Virtual Environment
set "PYTHON_EXE=python"
set "PIP_EXE=pip"
set "PYINSTALLER_EXE=pyinstaller"

if exist "venv\Scripts\python.exe" (
    echo [✓] Virtual environment detected at venv\
    set "PYTHON_EXE=venv\Scripts\python.exe"
    set "PIP_EXE=venv\Scripts\pip.exe"
    set "PYINSTALLER_EXE=venv\Scripts\pyinstaller.exe"
) else (
    echo [!] No virtual environment found. Using global Python.
    REM Check if Python is installed globally
    python --version >nul 2>&1
    if errorlevel 1 (
        echo ERROR: Python is not installed or not in PATH!
        echo Please install Python 3.8+ or create a virtual environment in 'venv'.
        pause
        exit /b 1
    )
)

echo [1/5] Verifying dependencies...
%PIP_EXE% list | findstr /i "pyinstaller dearpygui paho-mqtt" >nul
if errorlevel 1 (
    echo WARNING: Some dependencies may be missing.
    echo Installing from requirements.txt...
    %PIP_EXE% install -r requirements.txt
    if errorlevel 1 (
        echo ERROR: Failed to install dependencies!
        pause
        exit /b 1
    )
)
echo [✓] Dependencies verified

echo.
echo [2/5] Cleaning previous build...
if exist "dist\WVM_FleetMonitor" rmdir /s /q dist\WVM_FleetMonitor
if exist "build\build_mqtt_client" rmdir /s /q build\build_mqtt_client
echo [✓] Clean complete

echo.
echo [3/5] Building executable with PyInstaller...
echo This may take 1-3 minutes...
echo.

%PYINSTALLER_EXE% --clean --noconfirm packaging\spec_files\build_mqtt_client.spec

if errorlevel 1 (
    echo ERROR: PyInstaller build failed!
    pause
    exit /b 1
)
echo [✓] Executable built successfully

echo.
echo [4/5] Verifying build output...
if not exist "dist\WVM_FleetMonitor\WVM_FleetMonitor.exe" (
    echo ERROR: Build output not found at dist\WVM_FleetMonitor\WVM_FleetMonitor.exe!
    pause
    exit /b 1
)
echo [✓] Build output verified

echo.
echo [5/5] Preparing packaging elements...
if not exist "dist\WVM_FleetMonitor\setup_firewall_fleet.ps1" (
    copy "packaging\firewall_rules\setup_firewall_fleet.ps1" "dist\WVM_FleetMonitor\setup_firewall_fleet.ps1" >nul
    echo [✓] Firewall script copied
)

echo.
echo ================================================
echo BUILD COMPLETE!
echo ================================================
echo.
echo Output location: %CD%\dist\WVM_FleetMonitor\
echo.
echo Next steps:
echo 1. Install NSIS from: https://nsis.sourceforge.io/
echo 2. Right-click packaging\nsis_installers\installer_fleet_monitor.nsi and select "Compile NSIS Script"
echo    OR use: "C:\Program Files (x86)\NSIS\makensis.exe" packaging\nsis_installers\installer_fleet_monitor.nsi
echo.
echo 3. The installer will be created as: WVM_FleetMonitor_Installer_v0.6.exe
echo 4. Run the installer with Administrator privileges
echo.
echo For manual testing:
echo    cd dist\WVM_FleetMonitor
echo    WVM_FleetMonitor.exe
echo.
pause
