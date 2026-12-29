@echo off
REM ============================================================
REM  Update Chimera.bat
REM  Run it AFTER pasting an update's files into this folder.
REM    1. checks the new Python files (a half-pasted update never reaches Chimera)
REM    2. installs any new Python packages from requirements.txt
REM    3. asks the open Chimera window to restart with the new files: it waits until
REM       nothing is running (report download, loadings, WhatsApp sending...), then
REM       reopens on the same screen. If Chimera isn't open, it starts it.
REM ============================================================
cd /d "%~dp0"
title Update Chimera

where py >nul 2>nul
if errorlevel 1 (
    echo [ERROR] Python's "py" launcher wasn't found. Install Python from https://www.python.org/downloads/
    pause
    exit /b 1
)
if not exist "backend\self_update.py" (
    echo [ERROR] backend\self_update.py is missing - paste every file of the update first.
    pause
    exit /b 1
)

echo.
echo  1/3  Checking the new files...
py -m compileall -q backend >"%TEMP%\chimera_check.txt" 2>&1
if errorlevel 1 (
    echo.
    echo [STOP] A Python file of the update is broken or only half pasted:
    type "%TEMP%\chimera_check.txt"
    echo.
    echo Chimera was NOT restarted - it keeps running as before. Paste the files again, then run this again.
    pause
    exit /b 1
)
echo       All files are fine.

echo.
echo  2/3  Installing any new packages (only what's missing)...
py -m pip install -r requirements.txt --disable-pip-version-check -q
if errorlevel 1 (
    echo [WARNING] Some packages couldn't be installed - see the lines above. Chimera still restarts;
    echo           only the features that need them won't work until they're installed.
)

echo.
echo  3/3  Restarting Chimera with the new files...
py backend\self_update.py --request
set RC=%errorlevel%
if "%RC%"=="0" goto done
if "%RC%"=="2" goto startit
if "%RC%"=="3" goto oldone
echo.
echo Chimera couldn't restart by itself - close it and open it again.
pause
exit /b 1

:oldone
echo.
echo Close Chimera now (the X at the top right). This window then opens it again for you.
echo From now on this .bat restarts Chimera by itself - closing it by hand is only needed this once.
:waitclose
timeout /t 2 /nobreak >nul
py backend\self_update.py --is-open-window
if not errorlevel 1 goto waitclose

:startit
start "" wscript.exe "%~dp0Run Chimera.vbs"
echo Chimera is starting.

:done
echo.
echo  Update finished. This window closes in 5 seconds.
timeout /t 5 >nul
exit /b 0
