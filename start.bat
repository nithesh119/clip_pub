@echo off
rem ---------------------------------------------------------------
rem  Shorts Clip Creator - start the web UI on Windows
rem  Usage: start.bat            (port 8000)
rem         start.bat 8080       (other port)
rem ---------------------------------------------------------------
setlocal
cd /d "%~dp0"
set PYTHONUTF8=1
set PYTHONIOENCODING=utf-8
set "PORT=%~1"
if "%PORT%"=="" set "PORT=8000"

if not exist ".venv\Scripts\python.exe" (
    echo First run: setting up ...
    call "%~dp0setup.bat"
    if not exist ".venv\Scripts\python.exe" exit /b 1
)
set "PY=%~dp0.venv\Scripts\python.exe"

rem --- API keys: re-merge keys.txt into .env if it changed (masked output); the app also loads .env ---
"%PY%" -m shorts_creator.settings --merge-keys

rem --- find ffmpeg (PATH, FFMPEG_PATH in .env, WinGet, C:\ffmpeg, Chocolatey, Scoop) ---
set "FFMPEG_EXE="
for /f "usebackq delims=" %%F in (`"%PY%" -m shorts_creator.doctor --ffmpeg-path`) do set "FFMPEG_EXE=%%F"
if not defined FFMPEG_EXE (
    echo.
    echo [ERROR] ffmpeg was not found.
    echo         Install it:  winget install --id Gyan.FFmpeg -e
    echo         then close this window and run start.bat again,
    echo         or add  FFMPEG_PATH=C:\path\to\ffmpeg\bin  to the .env file.
    pause
    exit /b 1
)
for %%D in ("%FFMPEG_EXE%") do set "PATH=%%~dpD;%PATH%"
echo Using ffmpeg: %FFMPEG_EXE%

echo.
echo Open on this PC:   http://localhost:%PORT%
echo Open on your phone (same Wi-Fi):
for /f "usebackq delims=" %%U in (`"%PY%" -m shorts_creator.doctor --lan-urls %PORT%`) do echo                     %%U
echo (If the phone can't connect, allow Python in the Windows Firewall prompt.)
echo Press Ctrl+C in this window to stop.
echo.

rem open the browser a few seconds after the server starts
start "" /b cmd /c "ping -n 5 127.0.0.1 >nul & start "" http://localhost:%PORT%"

"%PY%" -m uvicorn webapp:app --host 0.0.0.0 --port %PORT%
if errorlevel 1 (
    echo.
    echo [ERROR] The server stopped with an error ^(see above^).
    echo         Port %PORT% busy? Try:  start.bat 8080
    pause
)
endlocal
