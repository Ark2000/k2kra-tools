@echo off
schtasks /End /TN "AndroidUsbSpeaker" >nul 2>&1
taskkill /F /IM usb_speaker_server.exe >nul 2>&1
for /f "skip=1 tokens=1,2" %%a in ('adb devices') do (
  if "%%b"=="device" (
    adb -s %%a shell am force-stop local.k2kra.usbspeaker >nul 2>&1
    adb -s %%a reverse --remove tcp:65531 >nul 2>&1
  )
)
