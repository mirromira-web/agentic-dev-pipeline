param(
    [Parameter(Mandatory = $false)]
    [string]$TargetRoot = ""
)

$ErrorActionPreference = "Stop"
$EngineRoot = Split-Path -Parent $PSScriptRoot
$SourcePlugin = Join-Path $EngineRoot "plugins\app-factory-guard"

if (-not (Test-Path $SourcePlugin)) {
    throw "Plugin source not found at: $SourcePlugin"
}

if ([string]::IsNullOrWhiteSpace($TargetRoot)) {
    $TargetRoot = Join-Path $env:USERPROFILE ".gemini\config\plugins\app-factory-guard"
}

New-Item -ItemType Directory -Path $TargetRoot -Force | Out-Null
New-Item -ItemType Directory -Path (Join-Path $TargetRoot "scripts") -Force | Out-Null
New-Item -ItemType Directory -Path (Join-Path $TargetRoot "rules") -Force | Out-Null

Copy-Item -Path (Join-Path $SourcePlugin "plugin.json") -Destination (Join-Path $TargetRoot "plugin.json") -Force
Copy-Item -Path (Join-Path $SourcePlugin "hooks.json") -Destination (Join-Path $TargetRoot "hooks.json") -Force
Copy-Item -Path (Join-Path $SourcePlugin "scripts\guard.mjs") -Destination (Join-Path $TargetRoot "scripts\guard.mjs") -Force
Copy-Item -Path (Join-Path $SourcePlugin "rules\AGENTS.md") -Destination (Join-Path $TargetRoot "rules\AGENTS.md") -Force

Write-Output "Installed app-factory-guard plugin to: $TargetRoot"
