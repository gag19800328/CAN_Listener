@echo off
setlocal
REM CAN Listener launcher for Windows.
REM First run creates .venv and installs requirements.

set "ROOT=%~dp0"
cd /d "%ROOT%"

if not exist "%ROOT%can_listener\__main__.py" (
  echo [ERROR] Cannot find "%ROOT%can_listener\__main__.py"
  echo         Please make sure the whole project folder was copied,
  echo         including the "can_listener" sub folder, next to run.bat.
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
  "%ROOT%.venv\Scripts\python.exe" -m pip install -r "%ROOT%requirements.txt"
  if errorlevel 1 exit /b 1
)

set "PYTHONPATH=%ROOT%;%PYTHONPATH%"
"%ROOT%.venv\Scripts\python.exe" -m can_listener %*
