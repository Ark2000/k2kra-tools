@echo off
setlocal
set "GAME_DIR=D:\SteamLibrary\steamapps\common\sandstorm"
set "GAME_EXE=%GAME_DIR%\Insurgency\Binaries\Win64\InsurgencyClient-Win64-Shipping.exe"

if not exist "%GAME_EXE%" (
  echo [ERROR] Game executable not found:
  echo   %GAME_EXE%
  pause
  exit /b 1
)

set "EOS_USE_ANTICHEATCLIENTNULL=1"
set "SteamAppId=581320"
set "SteamGameId=581320"
start "" /D "%GAME_DIR%\Insurgency\Binaries\Win64" "%GAME_EXE%"
endlocal
