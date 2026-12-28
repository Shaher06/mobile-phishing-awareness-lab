@echo off
if not exist "%~dp0..\venv\Scripts\python.exe" (
  echo Setup needed. Run install.ps1 first.
  exit /b 1
)
"%~dp0..\venv\Scripts\python.exe" "%~dp0..\console.py"
