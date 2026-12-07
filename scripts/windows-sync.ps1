param(
    [Parameter(Mandatory = $false)]
    [string]$RepoDir = (Split-Path -Parent $PSScriptRoot),

    [Parameter(Mandatory = $false)]
    [string]$BaseBranch = "main"
)

$ErrorActionPreference = "Stop"

if (-not (Test-Path (Join-Path $RepoDir ".git"))) {
    Write-Warning "Not a git repository: $RepoDir"
    exit 1
}

function Show-Notification {
    param([string]$Title, [string]$Body)
    try {
        Add-Type -AssemblyName System.Windows.Forms -ErrorAction Stop
        Add-Type -AssemblyName System.Drawing -ErrorAction Stop
        $notify = New-Object System.Windows.Forms.NotifyIcon
        $notify.Icon = [System.Drawing.SystemIcons]::Information
        $notify.Visible = $true
        $notify.ShowBalloonTip(7000, $Title, $Body, [System.Windows.Forms.ToolTipIcon]::Info)
        Start-Sleep -Milliseconds 500
        $notify.Dispose()
    } catch {
        Write-Output "[$Title] $Body"
    }
}

Push-Location $RepoDir
try {
    $remotes = git remote
    if (-not ($remotes -contains "origin")) {
        Write-Output "No 'origin' remote configured yet; skipping sync."
        exit 0
    }

    git fetch --all --tags --prune 2>&1 | Out-Null

    $markerFile = Join-Path $RepoDir ".git\pipeline-last-sync"
    $lastSha = if (Test-Path $markerFile) { (Get-Content $markerFile -Raw).Trim() } else { "" }
    $remoteSha = (git rev-parse "origin/$BaseBranch" 2>$null)
    if ([string]::IsNullOrWhiteSpace($remoteSha)) {
        exit 0
    }
    $remoteSha = $remoteSha.Trim()

    if ($remoteSha -eq $lastSha) {
        Write-Output "Already synced at $remoteSha."
        exit 0
    }

    $dirty = git status --porcelain
    $latestTag = (git describe --tags --abbrev=0 "origin/$BaseBranch" 2>$null)
    if ($latestTag) { $latestTag = $latestTag.Trim() } else { $latestTag = $remoteSha.Substring(0, 7) }

    if ([string]::IsNullOrWhiteSpace($dirty)) {
        $currentBranch = (git rev-parse --abbrev-ref HEAD).Trim()
        if ($currentBranch -eq $BaseBranch) {
            git pull --ff-only origin $BaseBranch | Out-Null
            Set-Content -Path $markerFile -Value $remoteSha -Encoding UTF8
            Show-Notification -Title "App Factory: новая итерация ($latestTag)" -Body "Ветка $BaseBranch обновлена до $remoteSha"
        } else {
            Write-Output "Current branch is '$currentBranch' (not '$BaseBranch'); fetching only."
        }
    } else {
        # Preserve uncommitted local work by syncing into a sibling worktree
        $repoName = Split-Path -Leaf $RepoDir
        $parentDir = Split-Path -Parent $RepoDir
        $syncedWt = Join-Path $parentDir "$repoName-synced"
        if (-not (Test-Path $syncedWt)) {
            git worktree add --detach $syncedWt "origin/$BaseBranch" | Out-Null
        } else {
            Push-Location $syncedWt
            try {
                git checkout --detach "origin/$BaseBranch" | Out-Null
            } finally {
                Pop-Location
            }
        }
        Set-Content -Path $markerFile -Value $remoteSha -Encoding UTF8
        Show-Notification -Title "App Factory: обновление в $repoName-synced" -Body "В основном каталоге есть несохранённые правки; итерация $latestTag выгружена в $syncedWt"
    }
} finally {
    Pop-Location
}
