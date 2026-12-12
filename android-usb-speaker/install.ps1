param(
    [string]$Serial = "",
    [switch]$RegisterTask,
    [switch]$RemoveTask
)

$ErrorActionPreference = 'Stop'
$dir = Split-Path -Parent $MyInvocation.MyCommand.Path
$pkg = 'local.k2kra.usbspeaker'
$taskName = 'AndroidUsbSpeaker'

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
    throw "No online ADB device found. Connect your Android device via USB and enable USB debugging."
}

if ($RemoveTask) {
    Unregister-ScheduledTask -TaskName $taskName -Confirm:$false -ErrorAction SilentlyContinue
    Write-Output "Removed scheduled task '$taskName'."
    exit 0
}

# 1. Build Windows WASAPI Loopback server using built-in .NET 4 csc.exe
$csc = 'C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe'
if (-not (Test-Path $csc)) { throw "csc.exe not found at $csc" }
Get-Process -Name 'usb_speaker_server' -ErrorAction SilentlyContinue | Stop-Process -Force
Start-Sleep -Milliseconds 200
& $csc /nologo /optimize+ "/out:$(Join-Path $dir 'usb_speaker_server.exe')" (Join-Path $dir 'usb_speaker_server.cs')
if ($LASTEXITCODE -ne 0) { throw "Failed to compile usb_speaker_server.cs" }
Write-Output "Built usb_speaker_server.exe"

# 2. Build Android APK using pure Python (requires cryptography)
python (Join-Path $dir 'build_apk.py')
if ($LASTEXITCODE -ne 0) { throw "Failed to build usbspeaker.apk (ensure Python + cryptography are installed)" }

# 3. Install & whitelist APK on connected Android device
$s = Resolve-UsbSerial $Serial
Write-Output "Target ADB device: $s"
adb -s $s shell "am force-stop $pkg" 2>$null | Out-Null
adb -s $s uninstall $pkg 2>$null | Out-Null
adb -s $s install (Join-Path $dir 'usbspeaker.apk')
if ($LASTEXITCODE -ne 0) { throw "adb install failed" }

adb -s $s shell "dumpsys deviceidle whitelist +$pkg" | Out-Null
adb -s $s shell "cmd appops set $pkg WAKE_LOCK allow" | Out-Null
adb -s $s shell "cmd appops set $pkg RUN_IN_BACKGROUND allow" | Out-Null
adb -s $s shell "cmd appops set $pkg RUN_ANY_IN_BACKGROUND allow" | Out-Null
adb -s $s shell "cmd appops set $pkg START_FOREGROUND allow" | Out-Null
adb -s $s shell "am set-standby-bucket $pkg active" 2>$null | Out-Null
Write-Output "Installed and whitelisted $pkg on $s"

# 4. Optionally register detached Windows Scheduled Task (runs without console window)
if ($RegisterTask) {
    $vbs = Join-Path $dir 'start-hidden.vbs'
    $action = New-ScheduledTaskAction -Execute 'wscript.exe' -Argument "`"$vbs`""
    $settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Seconds 0) -MultipleInstances IgnoreNew
    Register-ScheduledTask -TaskName $taskName -Action $action -Settings $settings -Force | Out-Null
    Write-Output "Registered scheduled task '$taskName'."
}
