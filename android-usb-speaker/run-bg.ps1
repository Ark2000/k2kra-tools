# Kept for existing shortcuts and tasks. start.cmd does everything now.
param([string]$Serial = "")
if ($Serial) { & "$PSScriptRoot\start.cmd" "--serial=$Serial" } else { & "$PSScriptRoot\start.cmd" }
