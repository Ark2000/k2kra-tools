@echo off
setlocal
cd /d "%~dp0"
title Sandstorm Local Trainer

where python >nul 2>nul
if errorlevel 1 (
  echo [ERROR] Python was not found in PATH. Please install Python 3.10+ first.
  pause
  exit /b 1
)

python -u sandstorm_trainer.py
set "RC=%ERRORLEVEL%"

if not "%RC%"=="0" (
  echo.
  echo Trainer exited with code %RC%. Read the messages above.
  pause
)
endlocal
