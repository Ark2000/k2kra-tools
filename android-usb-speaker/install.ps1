<#
Builds usb_speaker_server.exe with the C# compiler that ships with Windows. The
Android player (player/usbspeaker) is embedded and copied to the device on first
use, so nothing gets installed there.

  -RegisterTask   also register the on-demand scheduled task "AndroidUsbSpeaker"
  -RemoveTask     only remove that task
#>
param(
    [switch]$RegisterTask,
    [switch]$RemoveTask
)

$ErrorActionPreference = 'Stop'
$taskName = 'AndroidUsbSpeaker'
$exe = Join-Path $PSScriptRoot 'usb_speaker_server.exe'
$new = Join-Path $PSScriptRoot 'usb_speaker_server.new.exe'

if ($RemoveTask) {
    Unregister-ScheduledTask -TaskName $taskName -Confirm:$false -ErrorAction SilentlyContinue
    Write-Output "Removed scheduled task '$taskName'."
    exit 0
}

$csc = Join-Path $env:WINDIR 'Microsoft.NET\Framework64\v4.0.30319\csc.exe'
if (-not (Test-Path $csc)) { throw "csc.exe not found at $csc" }
& $csc /nologo /optimize+ /target:winexe "/resource:$PSScriptRoot\player\usbspeaker,usbspeaker" "/out:$new" "$PSScriptRoot\usb_speaker_server.cs"
if ($LASTEXITCODE -ne 0) { throw 'Compiling usb_speaker_server.cs failed' }
Start-Process $new '--stop' -Wait     # a running copy would keep the file locked
Move-Item -Force $new $exe
Write-Output "Built $exe"

# Version 1 of this tool installed an app on the device. Nothing uses it any more.
$app = 'local.k2kra.usbspeaker'
if (Get-Command adb -ErrorAction SilentlyContinue) {
    foreach ($line in (adb devices)) {
        if ($line -notmatch '^(\S+)\tdevice$') { continue }
        $serial = $Matches[1]
        if (adb -s $serial shell pm list packages $app) {
            adb -s $serial uninstall $app | Out-Null
            Write-Output "Removed the old speaker app from $serial"
        }
        if ((adb -s $serial reverse --list) -match 'tcp:65531') { adb -s $serial reverse --remove tcp:65531 }
    }
}

if ($RegisterTask) {
    $action = New-ScheduledTaskAction -Execute $exe
    $settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Seconds 0) -MultipleInstances IgnoreNew
    Register-ScheduledTask -TaskName $taskName -Action $action -Settings $settings -Force | Out-Null
    Write-Output "Registered scheduled task '$taskName'."
}
