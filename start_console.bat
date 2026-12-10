@echo off
setlocal
cd /d "%~dp0"

set "URL=http://127.0.0.1:8765"

set "APP_BROWSER="
if exist "%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe" set "APP_BROWSER=%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe"
if not defined APP_BROWSER if exist "%ProgramFiles%\Microsoft\Edge\Application\msedge.exe" set "APP_BROWSER=%ProgramFiles%\Microsoft\Edge\Application\msedge.exe"
if not defined APP_BROWSER if exist "%ProgramFiles%\Google\Chrome\Application\chrome.exe" set "APP_BROWSER=%ProgramFiles%\Google\Chrome\Application\chrome.exe"
if not defined APP_BROWSER if exist "%LocalAppData%\Google\Chrome\Application\chrome.exe" set "APP_BROWSER=%LocalAppData%\Google\Chrome\Application\chrome.exe"

if /i "%~1"=="--open-only" (
    call :open_ui
    exit /b 0
)

title Crawl Console Server

set "PY=python"
if exist ".venv\Scripts\python.exe" set "PY=.venv\Scripts\python.exe"

"%PY%" --version >nul 2>&1
if errorlevel 1 (
    echo [ERROR] Python not found. Please install Python 3.11+ from https://www.python.org/
    pause
    exit /b 1
)

rem First-time machine setup: install Python packages if missing
"%PY%" -c "import fastapi, uvicorn, pydantic, yaml, chess, numpy, cv2, mss, pydirectinput" >nul 2>&1
if errorlevel 1 (
    echo Installing Python dependencies from requirements.txt ...
    "%PY%" -m pip install -r requirements.txt
    if errorlevel 1 (
        echo [ERROR] Failed to install dependencies.
        pause
        exit /b 1
    )
)

rem First-time machine setup: download Stockfish 19 if missing
if not exist "vendor\stockfish\stockfish-windows-x86-64-universal.exe" (
    echo Stockfish engine not found — downloading official Stockfish release ...
    "%PY%" main.py setup
    if errorlevel 1 (
        pause
        exit /b 1
    )
)

netstat -ano | findstr ":8765 " | findstr "LISTENING" >nul 2>&1
if %errorlevel%==0 (
    echo Crawl Console is already running on %URL%
    call :open_ui
    exit /b 0
)

echo Starting Crawl Console at %URL% ...
echo Close the Crawl app window (or press Ctrl+C) to shut everything down cleanly.
start "" /b cmd /c timeout /t 2 /nobreak ^>nul ^&^& call "%~f0" --open-only

"%PY%" main.py serve --exit-on-close
if errorlevel 1 (
    echo.
    echo [ERROR] Crawl Console exited with an error.
    pause
)
exit /b %errorlevel%

:open_ui
if defined APP_BROWSER (
    start "" "%APP_BROWSER%" --app=%URL% --window-size=1120,860
) else (
    start "" "%URL%"
)
exit /b 0
