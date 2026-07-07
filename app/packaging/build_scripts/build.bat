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
echo ================================================
echo BUILD COMPLETE!
echo ================================================
echo.
echo Output location: %CD%\dist\WVM\
echo.
echo Next steps:
echo 1. Install NSIS from: https://nsis.sourceforge.io/
echo 2. Right-click packaging\nsis_installers\installer.nsi and select "Compile NSIS Script"
echo    OR use: "C:\Program Files (x86)\NSIS\makensis.exe" packaging\nsis_installers\installer.nsi
echo.
echo 3. The installer will be created as: WVM_Installer_v1.0.exe
echo 4. Run the installer with Administrator privileges
echo.
echo For manual testing:
echo    cd dist\WVM
echo    WVM.exe
echo.
pause
