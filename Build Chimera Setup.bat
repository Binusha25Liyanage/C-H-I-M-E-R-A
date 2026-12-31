@echo off
REM ============================================================
REM  Build Chimera Setup.bat
REM  Makes ONE file, Output\Chimera_Setup_<version>.exe, to give to any Windows PC:
REM    - a PC without Chimera: it installs Chimera (it downloads the packages there, with the magma bar)
REM    - a PC WITH Chimera: it UPDATES it and keeps all of that PC's data (databases, settings, SFA login,
REM      WhatsApp session, schedules); a backup is made first and everything is put back if anything fails
REM  The other PC needs only Google Chrome and internet. No Python, no project folder.
REM    1. checks the Python files
REM    2. asks for the version number (each new setup must be higher, so the other PC sees it as an update)
REM    3. installs what the build needs (packages + PyInstaller)
REM    4. makes the setup .exe and opens the Output folder
REM ============================================================
cd /d "%~dp0"
title Build Chimera Setup

where py >nul 2>nul
if errorlevel 1 (
    echo [ERROR] Python's "py" launcher wasn't found. Install Python from https://www.python.org/downloads/
    pause
    exit /b 1
)

echo.
echo  1/4  Checking the Python files...
py -m compileall -q backend installer >"%TEMP%\chimera_check.txt" 2>&1
if errorlevel 1 (
    echo [STOP] A Python file is broken or only half pasted:
    type "%TEMP%\chimera_check.txt"
    pause
    exit /b 1
)

echo.
if not exist VERSION echo 1.0.0>VERSION
set /p OLDVER=<VERSION
for /f %%v in ('py -c "v=[int(x) for x in open('VERSION').read().strip().split('.')]; v[-1]+=1; print('.'.join(map(str,v)))"') do set NEXT=%%v
echo  2/4  The last setup was version %OLDVER%.
set VER=%NEXT%
set /p VER=      Version for this setup [press Enter for %NEXT%]: 
py -c "import sys; p=[int(x) for x in sys.argv[1].split('.')]; q=[int(x) for x in sys.argv[2].split('.')]; sys.exit(0 if p>q else 1)" %VER% %OLDVER% 2>nul
if errorlevel 1 (
    echo [STOP] "%VER%" must be a number like 1.0.4 and higher than %OLDVER%, or PCs with %OLDVER% won't update.
    pause
    exit /b 1
)
echo       What's new in %VER% is shown in the setup: installer\whats_new.txt
choice /c YN /n /m "      Edit it now? [Y/N] "
if not errorlevel 2 (
    notepad "installer\whats_new.txt"
)

echo.
echo  3/4  Installing what the build needs...
py -m pip install -r requirements.txt pyinstaller --disable-pip-version-check -q
if errorlevel 1 (
    echo [STOP] Packages couldn't be installed - see the lines above.
    pause
    exit /b 1
)

echo.
echo  4/4  Making Chimera_Setup_%VER%.exe...
py installer\build_setup.py --version %VER%
if errorlevel 1 (
    echo [STOP] The setup couldn't be made - see the lines above.
    pause
    exit /b 1
)
>VERSION echo %VER%

echo.
echo  Done: Output\Chimera_Setup_%VER%.exe
echo  Give that one file to the other PC and double-click it there - it installs, or updates and keeps the data.
start "" explorer.exe "%~dp0Output"
pause
exit /b 0
