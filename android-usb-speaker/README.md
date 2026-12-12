# android-usb-speaker

Turn any USB-connected Android phone or tablet into a low-latency, lossless external PC speaker (~45–60 ms end-to-end, 48 kHz 16-bit stereo PCM) with zero third-party SDKs.

## Why

- **USB wired (`adb reverse`)**: avoids Wi-Fi jitter and Bluetooth audio compression.
- **Android FastMixer (`PERFORMANCE_MODE_LOW_LATENCY`)**: bypasses Android's 140–220 ms Deep Buffer mixer and locks onto the hardware fast-track output (`AudioOut` FastMixer).
- **Closed-loop clock-drift servo**: PC and Android quartz crystals run at slightly different rates (e.g. 48000.0 Hz vs 48001.4 Hz), which causes naive streamers to stutter after a few minutes. The Android client tracks `framesWritten - AudioTrack.getPlaybackHeadPosition()` and micro-adjusts by ±1 frame (0.02 ms, inaudible) whenever fill drifts outside 20–45 ms, keeping playback glitch-free indefinitely.
- **Windows MMCSS `Pro Audio` + Android `PARTIAL_WAKE_LOCK`**: prevents Windows foreground load or OEM background app freezers from starving audio.
- **Zero Android SDK / JDK / NuGet**: the Windows server compiles with built-in .NET 4 `csc.exe`, and `build_apk.py` assembles and v2-signs a ~6 KB Android APK directly in Python.

## Requirements

- Windows 10/11 (built-in .NET Framework 4 `csc.exe`)
- `adb` in `PATH` with USB debugging enabled on the Android device
- Python 3 + `cryptography` (`pip install cryptography`) for building the APK

## Setup & Use

First-time build and install onto your connected Android device:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\install.ps1
```

Then double-click `start.cmd` (runs silently in the background with no console window) and `stop.cmd` to stop.

To also register a standalone Windows Scheduled Task (`AndroidUsbSpeaker`):

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\install.ps1 -RegisterTask
# Remove later:
powershell -NoProfile -ExecutionPolicy Bypass -File .\install.ps1 -RemoveTask
```

## Tip: Mute the PC's built-in speakers

WASAPI loopback captures whatever Windows sends to the active playback device, so muting the active speaker silences the stream too. To hear audio **only** on the Android device, switch Windows' default output device to a virtual sink (such as `Steam Streaming Speakers`, `Virtual Desktop Audio`, or `VB-Cable`) at 100% volume. The server automatically detects playback device changes (`AUDCLNT_E_DEVICE_INVALIDATED`) and reconnects within 0.5 s.

## Files

| File | Purpose |
|---|---|
| `usb_speaker_server.cs` | Windows WASAPI Loopback + MMCSS Pro Audio TCP server |
| `build_apk.py` | Pure-Python binary AXML + Dalvik DEX + APK v2 signer (~6 KB APK) |
| `install.ps1` | Builds both sides, installs & whitelists APK via ADB |
| `run-bg.ps1` | Sets `adb reverse`, starts Android service, runs PC server |
| `start-hidden.vbs` / `start.cmd` | Silent background launcher (no console flash) |
| `stop.cmd` | Stops PC server, Android service, and reverse tunnel |

## Logs

Check `usb_speaker_server.log` if audio does not start.
