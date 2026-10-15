@echo off
cd /d "%~dp0\..\.."
REM Complete build and packaging script for WVM Application
REM This script will build the executable and create an installer

setlocal enabledelayedexpansion

echo.
echo ================================================
echo WVM Application - Build and Packaging Script
echo ================================================
echo.

set /p APP_VERSION="Enter version number (default: 1.0): "
if "!APP_VERSION!"=="" set "APP_VERSION=1.0"
echo Building WVM Application version !APP_VERSION!...
echo __version__ = "!APP_VERSION!"> src\version.py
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

echo [1/5] Verifying dependencies...
%PIP_EXE% list | findstr /i "pyinstaller dearpygui scipy numpy" >nul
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
if exist "dist" rmdir /s /q dist
if exist "build" rmdir /s /q build
echo [✓] Clean complete

echo.
echo [3/5] Building executable with PyInstaller...
echo This may take 2-5 minutes...
echo.

%PYINSTALLER_EXE% --clean --noconfirm packaging\spec_files\build_wvm.spec

if errorlevel 1 (
    echo ERROR: PyInstaller build failed!
    pause
    exit /b 1
)
echo [✓] Executable built successfully

echo.
echo [4/5] Verifying build output...
if not exist "dist\WVM\WVM.exe" (
    echo ERROR: Build output not found at dist\WVM\WVM.exe!
    pause
    exit /b 1
)
echo [✓] Build output verified

echo.
echo [5/5] Preparing installer package...
if not exist "dist\WVM\setup_firewall.ps1" (
    copy "packaging\firewall_rules\setup_firewall.ps1" "dist\WVM\setup_firewall.ps1"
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
"!MAKENSIS_EXE!" /DVERSION=!APP_VERSION! packaging\nsis_installers\installer.nsi
if errorlevel 1 (
    echo ERROR: makensis compilation failed!
    pause
    exit /b 1
)
echo [✓] Installer created: WVM_Installer_v!APP_VERSION!.exe

:build_end
echo.
echo ================================================
echo BUILD COMPLETE!
echo ================================================
echo.
echo Output location: %CD%\dist\WVM\
if exist "WVM_Installer_v!APP_VERSION!.exe" (
    echo Installer file: %CD%\WVM_Installer_v!APP_VERSION!.exe
)
echo.
echo For manual testing:
echo    cd dist\WVM
echo    WVM.exe
echo.
pause
