@echo off
setlocal
title LoRaRead
cd /d "%~dp0"

rem ---- find Python 3.11+ ----
set "PY="
where py >nul 2>nul && (py -3 -c "import sys; sys.exit(0 if sys.version_info>=(3,11) else 1)" >nul 2>nul && set "PY=py -3")
if not defined PY (
  where python >nul 2>nul && (python -c "import sys; sys.exit(0 if sys.version_info>=(3,11) else 1)" >nul 2>nul && set "PY=python")
)
if not defined PY (
  echo [LoRaRead] Python 3.11+ was not found. Install it from https://www.python.org/downloads/ ^(tick "Add to PATH"^).
  pause
  exit /b 1
)

rem ---- virtual environment ----
if not exist ".venv\Scripts\python.exe" (
  echo [LoRaRead] Creating virtual environment...
  %PY% -m venv .venv || (echo [LoRaRead] venv creation failed & pause & exit /b 1)
  set "FIRSTRUN=1"
)
set "VPY=.venv\Scripts\python.exe"

rem ---- install requirements only when requirements.txt changed ----
for /f "delims=" %%H in ('%VPY% -c "import hashlib;print(hashlib.sha256(open('requirements.txt','rb').read()).hexdigest())"') do set "REQHASH=%%H"
set "OLDHASH="
if exist ".venv\.req_hash" set /p OLDHASH=<".venv\.req_hash"
if not "%REQHASH%"=="%OLDHASH%" (
  echo [LoRaRead] Installing dependencies...
  %VPY% -m pip install --upgrade pip >nul
  %VPY% -m pip install -r requirements.txt
  if errorlevel 1 (
    echo.
    echo [LoRaRead] Dependency install failed. If you are on a very new Python, install Python 3.12
    echo            and delete the .venv folder, then run this launcher again.
    pause
    exit /b 1
  )
  >".venv\.req_hash" echo %REQHASH%
)

rem ---- first run: one-click LoRaRead icons on the Desktop and in the Start Menu
if defined FIRSTRUN (
  echo [LoRaRead] Creating Desktop and Start Menu shortcuts...
  %VPY% -m loraread --install-shortcut
)

rem ---- console mode for troubleshooting:  run_loraread.bat --console [--debug]
if /i "%~1"=="--console" (
  shift
  echo [LoRaRead] Starting in this console... ^(Ctrl+C to stop^)
  %VPY% -m loraread %2 %3 %4 %5
  pause
  exit /b
)

rem ---- normal: start without a console window. LoRaRead opens in its own app window.
rem      If it is already running, this just opens another window onto it.
echo [LoRaRead] Starting... (log: data\loraread.log)
start "" ".venv\Scripts\pythonw.exe" -m loraread %*
endlocal
