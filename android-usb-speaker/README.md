# android-usb-speaker

Use a phone or tablet on a USB cable as the PC's speaker, with low latency and without quality loss. Nothing gets installed on the device: a small native player is copied over adb and runs only while the PC is connected.

Measured on a Windows 11 laptop with an Android 17 tablet (Snapdragon 8s Gen 3):

| Stage | Version 1 | Now |
|---|---|---|
| Windows mixer to recording | 80 ms (laptop sound card) | 8 ms (virtual sound card) |
| Recording to speaker | 50-85 ms | 15-25 ms |
| **Total** | **about 130-160 ms** | **about 25-35 ms** |

The figures come from audio timestamps on both ends, stage by stage, without an acoustic measurement.

## Requirements

- Windows 10 or 11. The server builds with the C# compiler that is part of Windows.
- `adb` in `PATH`, and USB debugging allowed on the device
- Android 8.0 or newer on a 64-bit ARM device
- Recommended: a virtual sound card, see below

## Use

Double-click `start.cmd` to start or restart, `stop.cmd` to stop. The first start builds `usb_speaker_server.exe`. After pulling a new version, run `install.ps1` to rebuild it:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\install.ps1
```

It keeps running in the background. The device can be unplugged and plugged in again at any time. Set the volume on the device.

For a scheduled task named `AndroidUsbSpeaker` that starts it on demand, use `install.ps1 -RegisterTask`, and `-RemoveTask` to remove it.

### Virtual sound card

The server records what Windows plays (WASAPI loopback). On a real sound card that recording can lag, because the driver hands it out after its own processing: 70 ms on the laptop this was built on. A virtual sound card has no such lag and keeps the PC itself quiet.

If one of these exists, it becomes the default output while a device is connected, and the previous output comes back when the device has been gone for 15 seconds or the server stops:

1. `Steam Streaming Speakers` (comes with Steam's Remote Play)
2. `CABLE Input` ([VB-CABLE](https://vb-audio.com/Cable/))
3. `Virtual Desktop Audio`

Picking another output in Windows is respected until the next connection. An app that keeps playing on the old output needs a restart.

### Options

Append to `start.cmd`:

| Option | Effect |
|---|---|
| `--keep-output` | Leave the Windows output alone and record whatever is the default |
| `--endpoint=NAME` | Record this output, by part of its name or its id. `usb_speaker_server.exe --list` shows them |
| `--serial=SERIAL` | Use this device. By default the first one on a cable; a Wi-Fi serial works too |
| `--margin=MS` | Allow for at least this much USB jitter. More latency, fewer gaps |
| `--no-mmap` | Use Android's ordinary mixer: about 20 ms more latency, but the vendor's sound effects apply |

## How it works

```
Windows mixer -> loopback capture -> adb -> USB -> adbd -> player -> audio DSP
                 usb_speaker_server.exe            player/usbspeaker
```

- **Capture** is driven by audio engine events on a real-time (MMCSS) thread and sends 32-bit float samples as they are.
- **Transport** talks to the adb server directly. It never queues more than 0.3 s: if USB stalls, late audio is dropped and playback continues live.
- **Output** uses AAudio's exclusive MMAP mode, where the player writes straight into the DSP's buffer. Some vendors allow it only for apps on a list; the player overrides that check in its own process.
- **Buffering** adapts. The player keeps just enough audio to survive the USB delays of the last minute, and lets about one short gap a minute through if that saves latency. Such a gap is filled by repeating the last few milliseconds in phase, so it does not click or drop out.
- **Clock drift** between PC and device is absorbed by playing up to 0.2 % faster or slower through a high-quality resampler.
- **Recovery** is automatic after unplugging, an adb restart, a changed audio device, a frozen player or a crash of the server. A second process supervises the first and puts the Windows output back if it dies.

The player runs as the adb shell user. Vendor power managers that freeze background apps leave it alone.

## Troubleshooting

`usb_speaker_server.log` records connections and, once a minute, latency and gaps:

```
latency 21 ms (19-24), 6 of it for USB jitter; 0 short gaps, 0 stalls, 0 device underruns, 0 ms lost
```

- **Nothing to hear**: is the media volume on the device up, and is the app playing on the current Windows output?
- **Gaps**: use another cable or USB port, avoid hubs, or try `--margin=15`.
- **Different sound than from apps on the device**: the vendor's equalizer is skipped. Use `--no-mmap` to get it back.

## Development

| File | Purpose |
|---|---|
| `usb_speaker_server.cs` | The Windows side: capture, transport, output switching, supervision |
| `player/player.c` | The Android side: receiving, AAudio output, status |
| `player/jitter.h` | Buffer sizing, resampling and gap concealment, free of I/O |
| `player/build.py` | Builds `player/usbspeaker` with Zig (`pip install ziglang==0.16.0`), no NDK needed |
| `player/test_player.py` | Replays hours of USB jitter through `jitter.h` in seconds |

`player/usbspeaker` is checked in, so Zig is only needed to change the player. `--trace=FILE` records real USB delays, which `test_player.py FILE` can replay.
