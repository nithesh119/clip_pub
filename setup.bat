@echo off
rem ---------------------------------------------------------------
rem  Shorts Clip Creator - one-time setup for Windows
rem  Creates .venv and installs requirements. Safe to run again.
rem ---------------------------------------------------------------
setlocal
cd /d "%~dp0"
set PYTHONUTF8=1

if exist ".venv\Scripts\python.exe" goto :install

echo Creating virtual environment (.venv) ...
where py >nul 2>nul
if %errorlevel%==0 (
    py -3.12 -m venv .venv 2>nul || py -3 -m venv .venv
) else (
    python -m venv .venv
)
if not exist ".venv\Scripts\python.exe" (
    echo.
    echo [ERROR] Could not create the virtual environment.
    echo         Install Python 3.12 from https://www.python.org/downloads/  ^(tick "Add python.exe to PATH"^)
    echo         or run:  winget install -e --id Python.Python.3.12
    pause
    exit /b 1
)

:install
echo Installing / updating packages ...
".venv\Scripts\python.exe" -m pip install --upgrade pip
".venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 (
    echo.
    echo [ERROR] pip install failed. Check your internet connection and try again.
    pause
    exit /b 1
)
".venv\Scripts\python.exe" -m pip install -U "yt-dlp[default,curl-cffi]"

if not exist ".env" if exist ".env.example" copy ".env.example" ".env" >nul

rem --- API keys: merge keys.txt / api_keys.txt / keys.env into .env (shows masked keys only) ---
rem     AI keys plus the optional B-roll keys PIXABAY_API_KEY / PEXELS_API_KEY (B-roll uses keyless Openverse first; these are fallbacks)
echo.
".venv\Scripts\python.exe" -m shorts_creator.settings --merge-keys

echo.
".venv\Scripts\python.exe" -m shorts_creator.doctor
if errorlevel 1 (
    echo.
    echo If ffmpeg is missing:  winget install --id Gyan.FFmpeg -e
    echo then close this window and run start.bat again.
    echo Or put FFMPEG_PATH=C:\path\to\ffmpeg\bin into the .env file.
)
echo.
echo Setup finished. Run start.bat to launch the app.
endlocal
exit /b 0
