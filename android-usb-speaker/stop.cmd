@echo off
rem Stops the speaker and gives Windows its previous sound output back.
if exist "%~dp0usb_speaker_server.exe" start "" /wait "%~dp0usb_speaker_server.exe" --stop
