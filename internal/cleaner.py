@echo off
setlocal EnableExtensions
cd /d "%~dp0"
title Building the Foyer installer

rem ---------------------------------------------------------------------------------------------
rem  build_installer.bat - makes   installer\Foyer_Setup.exe   : ONE file that either installs Foyer
rem  on a PC or copies a portable Foyer to a folder / USB drive (the person chooses when it starts).
rem  It packs the program in dist\Foyer, building it first (build_exe.bat) when that does not exist yet.
rem  It uses Inno Setup, a free tool; if it is missing this file offers to install it for you.
rem ---------------------------------------------------------------------------------------------

set "LOG=%~dp0build_installer.log"
echo Installer build started %date% %time% > "%LOG%"

echo.
echo   Foyer - building the installer
echo   -------------------------------
echo.

rem ---- 1. the program itself ----
if exist "dist\Foyer\Foyer.exe" goto :have_exe
echo   Foyer.exe has not been built yet - building it first...
echo.
set "FOYER_CHAINED=1"
call "%~dp0build_exe.bat"
if errorlevel 1 goto :end_fail
if not exist "dist\Foyer\Foyer.exe" goto :end_fail
echo.
goto :find_tool

:have_exe
echo   Using the program already built in dist\Foyer.
echo   If you changed Foyer's code since, run build_exe.bat first so the installer gets the new version.
echo.

rem ---- 2. Inno Setup ----
:find_tool
call :find_iscc
if defined ISCC goto :have_iscc

echo   Inno Setup, the free tool that makes installers, is not installed.
echo   You can also get it yourself from https://jrsoftware.org/isdl.php
echo.
where winget >nul 2>nul
if errorlevel 1 goto :no_iscc
choice /c YN /m "  Install it now with winget - Windows may ask for permission"
if errorlevel 2 goto :no_iscc
echo.
echo   Installing Inno Setup...
winget install -e --id JRSoftware.InnoSetup --silent --accept-package-agreements --accept-source-agreements >> "%LOG%" 2>&1
call :find_iscc
if defined ISCC goto :have_iscc
goto :no_iscc

:have_iscc
echo   Making the installer - about a minute...
"%ISCC%" /Q "Foyer.iss" >> "%LOG%" 2>&1
if errorlevel 1 goto :fail
if not exist "installer\Foyer_Setup.exe" goto :fail

echo.
echo   Done. Your installer is:
echo.
echo       %~dp0installer\Foyer_Setup.exe
echo.
echo   It is one file: copy it to any PC. When it starts it asks whether to install Foyer on that
echo   computer or to make a portable copy in a folder or on a USB drive.
echo.
echo   Windows may say "Windows protected your PC" the first time - click More info, then Run anyway.
echo.
start "" explorer "%~dp0installer"
goto :end_ok

:no_iscc
echo.
echo   Cannot continue without Inno Setup. Install it from https://jrsoftware.org/isdl.php
echo   then run this file again.
goto :end_fail

:fail
echo.
echo   The installer could not be built. Last lines of build_installer.log:
echo   ----------------------------
powershell -NoProfile -Command "Get-Content -LiteralPath $env:LOG -Tail 25"
echo   ----------------------------
echo   This needs Inno Setup 6.3 or newer. Send me these lines if you are unsure what they mean.
goto :end_fail

:end_fail
echo.
pause
exit /b 1

:end_ok
pause
exit /b 0

:find_iscc
set "ISCC="
if exist "%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe" set "ISCC=%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe"
if exist "%ProgramFiles%\Inno Setup 6\ISCC.exe" set "ISCC=%ProgramFiles%\Inno Setup 6\ISCC.exe"
if exist "%LOCALAPPDATA%\Programs\Inno Setup 6\ISCC.exe" set "ISCC=%LOCALAPPDATA%\Programs\Inno Setup 6\ISCC.exe"
exit /b 0
