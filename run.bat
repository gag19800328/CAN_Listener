@echo off
REM CAN Listener - Windows 啟動腳本 (第一次執行會自動安裝相依套件)
cd /d %~dp0
if not exist .venv (
  py -3 -m venv .venv || python -m venv .venv
  .venv\Scripts\python -m pip install -r requirements.txt
)
.venv\Scripts\python -m can_listener %*
