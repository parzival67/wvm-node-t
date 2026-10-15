@echo off
cd /d "%~dp0\..\.."
REM Complete build script for WVM Fleet Monitor (MQTT Test Client)
REM This script will build the executable using PyInstaller and create an installer

setlocal enabledelayedexpansion

echo.
echo ================================================
echo WVM Fleet Monitor - Build Script
echo ================================================
echo.

set /p APP_VERSION="Enter version number (default: 1.0): "
if "!APP_VERSION!"=="" set "APP_VERSION=1.0"
echo Building WVM Fleet Monitor version !APP_VERSION!...
echo __version__ = "!APP_VERSION!"> src\fleet_monitor\version.py
echo.

REM Detect Python / Virtual Environment
set "PYTHON_EXE=python"
set "PIP_EXE=python -m pip"
set "PYINSTALLER_EXE=python -m PyInstaller"

if exist "venv\Scripts\python.exe" (
    echo [✓] Virtual environment detected at venv\
    set "PYTHON_EXE=venv\Scripts\python.exe"
    set "PIP_EXE=venv\Scripts\python.exe -m pip"
    set "PYINSTALLER_EXE=venv\Scripts\python.exe -m PyInstaller"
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

echo [1/6] Verifying dependencies...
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
echo [2/6] Cleaning previous build...
if exist "dist\WVM_FleetMonitor" rmdir /s /q dist\WVM_FleetMonitor
if exist "build\build_mqtt_client" rmdir /s /q build\build_mqtt_client
echo [✓] Clean complete

echo.
echo [3/6] Building executable with PyInstaller...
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
echo [4/6] Verifying build output...
if not exist "dist\WVM_FleetMonitor\WVM_FleetMonitor.exe" (
    echo ERROR: Build output not found at dist\WVM_FleetMonitor\WVM_FleetMonitor.exe!
    pause
    exit /b 1
)
echo [✓] Build output verified

echo.
echo [5/6] Preparing packaging elements...
if not exist "dist\WVM_FleetMonitor\setup_firewall_fleet.ps1" (
    copy "packaging\firewall_rules\setup_firewall_fleet.ps1" "dist\WVM_FleetMonitor\setup_firewall_fleet.ps1" >nul
    echo [✓] Firewall script copied
)

echo.
echo [6/6] Compiling installer with NSIS...
set "MAKENSIS_EXE=C:\Program Files (x86)\NSIS\makensis.exe"
if not exist "!MAKENSIS_EXE!" (
    set "MAKENSIS_EXE=C:\Program Files\NSIS\makensis.exe"
)
if not exist "!MAKENSIS_EXE!" (
    makensis.exe /VERSION >nul 2>&1
    if not errorlevel 1 (
        set "MAKENSIS_EXE=makensis.exe"
    ) else (
        echo WARNING: makensis.exe not found at standard paths or PATH.
        echo Please install NSIS from https://nsis.sourceforge.io/
        echo Skipping automatic installer generation.
        goto build_end
    )
)

echo Packaging with version !APP_VERSION!...
"!MAKENSIS_EXE!" /DVERSION=!APP_VERSION! packaging\nsis_installers\installer_fleet_monitor.nsi
if errorlevel 1 (
    echo ERROR: makensis compilation failed!
    pause
    exit /b 1
)
echo [✓] Installer created: WVM_FleetMonitor_Installer_v!APP_VERSION!.exe

:build_end
echo.
echo ================================================
echo BUILD COMPLETE!
echo ================================================
echo.
echo Output location: %CD%\dist\WVM_FleetMonitor\
if exist "WVM_FleetMonitor_Installer_v!APP_VERSION!.exe" (
    echo Installer file: %CD%\WVM_FleetMonitor_Installer_v!APP_VERSION!.exe
)
echo.
echo For manual testing:
echo    cd dist\WVM_FleetMonitor
echo    WVM_FleetMonitor.exe
echo.
pause
