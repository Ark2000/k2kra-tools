@echo off
rem Starts or restarts the speaker. Options are passed on, see README.md.
if not exist "%~dp0usb_speaker_server.exe" powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0install.ps1" || exit /b 1
start "" "%~dp0usb_speaker_server.exe" %*
