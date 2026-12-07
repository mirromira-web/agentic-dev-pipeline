param(
    [Parameter(Mandatory = $false)]
    [string]$RepoDir = (Get-Location).Path,

    [Parameter(Mandatory = $false)]
    [int]$IntervalMinutes = 10
)

$ErrorActionPreference = "Stop"
$RepoDir = (Resolve-Path $RepoDir).Path
$RepoName = Split-Path -Leaf $RepoDir
$SyncScript = Join-Path $PSScriptRoot "windows-sync.ps1"

if (-not (Test-Path $SyncScript)) {
    throw "Central sync script not found: $SyncScript"
}
if (-not (Test-Path (Join-Path $RepoDir ".git"))) {
    throw "Target directory is not a git repository: $RepoDir"
}

$TaskName = "AgenticPipelineAutoSync-$RepoName"
$Args = "-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$SyncScript`" -RepoDir `"$RepoDir`""

$Action = New-ScheduledTaskAction -Execute "powershell.exe" -Argument $Args
$TriggerLogon = New-ScheduledTaskTrigger -AtLogOn
$TriggerPeriodic = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) -RepetitionInterval (New-TimeSpan -Minutes $IntervalMinutes)
$Settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable

Register-ScheduledTask -TaskName $TaskName -Action $Action -Trigger @($TriggerLogon, $TriggerPeriodic) -Settings $Settings -Force | Out-Null
Write-Output "Registered Windows Scheduled Task '$TaskName' (at logon + every $IntervalMinutes min) for $RepoDir using central sync script $SyncScript"
