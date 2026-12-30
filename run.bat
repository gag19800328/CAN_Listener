@echo off
setlocal
REM CAN Listener backend launcher for Windows.
REM First run creates .venv and installs requirements.
REM   run.bat                                  local only (http://127.0.0.1:8765)
REM   run.bat --host 0.0.0.0                   allow other PCs on the LAN

set "ROOT=%~dp0"
cd /d "%ROOT%"

if not exist "%ROOT%backend\can_listener\__main__.py" (
  echo [ERROR] Cannot find "%ROOT%backend\can_listener\__main__.py"
  echo         Please make sure the whole project folder was copied,
  echo         including the "backend" and "frontend" folders, next to run.bat.
  exit /b 1
)

if not exist "%ROOT%.venv\Scripts\python.exe" (
  echo Creating virtual environment...
  py -3 -m venv "%ROOT%.venv" 2>nul || python -m venv "%ROOT%.venv"
  if errorlevel 1 (
    echo [ERROR] Failed to create venv. Please install Python 3.10+ from python.org
    exit /b 1
  )
)

"%ROOT%.venv\Scripts\python.exe" -c "import can, serial, aiohttp" 2>nul
if errorlevel 1 (
  echo Installing requirements...
  "%ROOT%.venv\Scripts\python.exe" -m pip install -r "%ROOT%backend\requirements.txt"
  if errorlevel 1 exit /b 1
)

set "PYTHONPATH=%ROOT%backend;%PYTHONPATH%"
"%ROOT%.venv\Scripts\python.exe" -m can_listener %*
