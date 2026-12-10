@echo off
setlocal EnableExtensions
cd /d "%~dp0"
title Building Foyer.exe

rem ---------------------------------------------------------------------------------------------
rem  build_exe.bat - turns Foyer into a normal Windows program:   dist\Foyer\Foyer.exe
rem  Needs Python 3.10 or newer (64-bit, with tcl/tk) and an internet connection the first time.
rem  Everything it does is written to build_exe.log next to this file.
rem ---------------------------------------------------------------------------------------------

set "LOG=%~dp0build_exe.log"
echo Foyer build started %date% %time% > "%LOG%"

echo.
echo   Foyer - building Foyer.exe
echo   ---------------------------
echo.

rem ---- find Python (the "py" launcher first, then "python"; the Microsoft Store stub does not count) ----
set "PY="
where py >nul 2>nul
if not errorlevel 1 (
    py -3 -c "import sys" >nul 2>nul
    if not errorlevel 1 set "PY=py -3"
)
if not defined PY (
    where python >nul 2>nul
    if not errorlevel 1 (
        python -c "import sys" >nul 2>nul
        if not errorlevel 1 set "PY=python"
    )
)
if not defined PY goto :nopython

%PY% -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>nul
if errorlevel 1 goto :oldpython
%PY% -c "import tkinter" >nul 2>nul
if errorlevel 1 goto :notk
%PY% -c "import struct, sys; sys.exit(0 if struct.calcsize('P') == 8 else 1)" >nul 2>nul
if errorlevel 1 (
    echo   Note: this is 32-bit Python. Foyer will build, but the one-click player setup downloads
    echo   a 64-bit engine, which a 32-bit program cannot use. 64-bit Python is recommended.
    echo.
)

rem ---- 1. a private environment, so the program only contains what Foyer really uses ----
echo   [1/4] Getting the build tools ready - the first time takes a minute or two...
if not exist ".build_env\Scripts\python.exe" (
    %PY% -m venv .build_env >> "%LOG%" 2>&1
    if errorlevel 1 goto :fail
)
".build_env\Scripts\python.exe" -m pip install --disable-pip-version-check -r requirements-build.txt >> "%LOG%" 2>&1
if errorlevel 1 goto :fail_net

rem ---- 2. build ----
echo   [2/4] Building Foyer - one to three minutes, please wait...
".build_env\Scripts\python.exe" -m PyInstaller --noconfirm --clean --distpath "%~dp0dist" --workpath "%~dp0build" Foyer.spec >> "%LOG%" 2>&1
if errorlevel 1 goto :fail
if not exist "dist\Foyer\Foyer.exe" goto :fail

rem ---- 3. check the finished program ----
echo   [3/4] Checking the finished program...
echo.
set "ST=%USERPROFILE%\.movie_organizer\selftest.txt"
if exist "%ST%" del "%ST%"
start "" /wait "dist\Foyer\Foyer.exe" --selftest
set "RC=%errorlevel%"
if exist "%ST%" (
    type "%ST%"
    type "%ST%" >> "%LOG%"
) else (
    echo   The check did not run at all - Foyer.exe could not even start.
    set "RC=1"
)
echo.
if not "%RC%"=="0" goto :fail_test

rem ---- 4. done ----
echo   [4/4] Done.
echo.
echo   Your program is the folder:   %~dp0dist\Foyer
echo   Start it with  Foyer.exe  inside that folder. Keep the whole folder together - you can copy it
echo   anywhere, for example next to your movies. Right-click Foyer.exe for "Pin to taskbar".
echo.
echo   If Windows says "Windows protected your PC": click More info, then Run anyway.
echo   That message appears for every program that has no paid publisher certificate.
echo.
if not defined FOYER_CHAINED start "" explorer "%~dp0dist\Foyer"
goto :end_ok

:nopython
echo   Python was not found on this computer.
echo   Install it from https://www.python.org/downloads/ - on the first screen tick "Add python.exe to PATH",
echo   and keep "tcl/tk and IDLE" ticked - then run this file again.
goto :end_fail

:oldpython
echo   This Python is too old. Please install Python 3.10 or newer from https://www.python.org/downloads/
echo   and run this file again.
goto :end_fail

:notk
echo   This Python has no Tk (the part that draws windows). Run the Python installer again,
echo   choose Modify, and make sure "tcl/tk and IDLE" is ticked. Then run this file again.
goto :end_fail

:fail_net
echo   Could not download the build tools. Check that you are online, then run this file again.
echo   If you are, the log below says why.
goto :show_log

:fail_test
echo   The program was built, but the check above found something missing - see the FAIL lines.
echo   Please send me those lines and the file build_exe.log.
goto :end_fail

:fail
echo   The build stopped with an error.
goto :show_log

:show_log
echo.
echo   Last lines of build_exe.log:
echo   ----------------------------
powershell -NoProfile -Command "Get-Content -LiteralPath $env:LOG -Tail 25"
echo   ----------------------------
echo   (If the build tools look broken, delete the folder .build_env and run this file again.)
goto :end_fail

:end_fail
echo.
if not defined FOYER_CHAINED pause
exit /b 1

:end_ok
if not defined FOYER_CHAINED pause
exit /b 0
