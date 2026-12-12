param(
    [string]$Serial = "",
    [int]$Port = 65531
)

$ErrorActionPreference = 'SilentlyContinue'
$dir = Split-Path -Parent $MyInvocation.MyCommand.Path
$exe = Join-Path $dir 'usb_speaker_server.exe'
$apk = Join-Path $dir 'usbspeaker.apk'
$pkg = 'local.k2kra.usbspeaker'

if (-not (Test-Path $exe) -or -not (Test-Path $apk)) {
    & (Join-Path $dir 'install.ps1') -Serial $Serial | Out-File (Join-Path $dir 'install.log')
}

function Resolve-UsbSerial([string]$requested) {
    if ($requested) { return $requested }
    $lines = adb devices | Select-Object -Skip 1 | Where-Object { $_ -match '\sdevice$' }
    foreach ($l in $lines) {
        $id = ($l -split '\s+')[0]
        if ($id -notmatch ':\d+$' -and $id -notmatch '_adb-tls-connect') {
            return $id
        }
    }
    if ($lines) { return (($lines | Select-Object -First 1) -split '\s+')[0] }
    return ""
}

$s = Resolve-UsbSerial $Serial
if (-not $s) {
    "[USB-Speaker] No ADB device found." | Out-File (Join-Path $dir 'usb_speaker_server.log')
    exit 1
}

# Ensure single server instance
Get-Process -Name 'usb_speaker_server' -ErrorAction SilentlyContinue | Stop-Process -Force
Start-Sleep -Milliseconds 200

# Ensure package is installed on device
$installed = adb -s $s shell "pm list packages $pkg"
if (-not ($installed -match $pkg)) {
    & (Join-Path $dir 'install.ps1') -Serial $s | Out-File (Join-Path $dir 'install.log')
}

# Set USB reverse tunnel & start Android FastMixer foreground service
adb -s $s reverse "tcp:$Port" "tcp:$Port" | Out-Null
adb -s $s shell "am start-foreground-service -n $pkg/.SpeakerService" | Out-Null

# Run server (streams to log)
& $exe "--port=$Port" *> (Join-Path $dir 'usb_speaker_server.log')
