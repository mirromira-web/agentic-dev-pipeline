param(
    [Parameter(Mandatory = $true)]
    [string]$ProjectName,

    [Parameter(Mandatory = $false)]
    [string]$TargetDir = "",

    [Parameter(Mandatory = $false)]
    [string]$PipelineRepo = "",

    [Parameter(Mandatory = $false)]
    [string]$PipelineRef = "main",

    [Parameter(Mandatory = $false)]
    [string]$RemoteUrl = "",

    [Parameter(Mandatory = $false)]
    [switch]$Attach
)

$ErrorActionPreference = "Stop"
$EngineRoot = Split-Path -Parent $PSScriptRoot

function Invoke-GitQuiet {
    param([string[]]$GitArgs, [string]$WorkDir = "")
    $prev = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        if ($WorkDir) {
            $out = & git -C $WorkDir @GitArgs 2>&1
        } else {
            $out = & git @GitArgs 2>&1
        }
        return [pscustomobject]@{
            ExitCode = $LASTEXITCODE
            Output = (($out | Out-String).Trim())
        }
    } finally {
        $ErrorActionPreference = $prev
    }
}

if ([string]::IsNullOrWhiteSpace($TargetDir)) {
    $TargetDir = Join-Path (Split-Path -Parent $EngineRoot) $ProjectName
}

if (Test-Path $TargetDir) {
    $existing = Get-ChildItem -Force $TargetDir | Measure-Object
    if ($existing.Count -gt 0 -and -not $Attach) {
        throw "Target directory '$TargetDir' already exists and is not empty. Use -Attach to connect an existing project."
    }
} else {
    New-Item -ItemType Directory -Path $TargetDir -Force | Out-Null
}
$TargetDir = (Resolve-Path $TargetDir).Path

# Resolve central App Factory engine GitHub repo (owner/repo)
if ([string]::IsNullOrWhiteSpace($PipelineRepo)) {
    if (Test-Path (Join-Path $EngineRoot ".git")) {
        $resOrigin = Invoke-GitQuiet -WorkDir $EngineRoot -GitArgs @("remote", "get-url", "origin")
        if ($resOrigin.ExitCode -eq 0 -and $resOrigin.Output) {
            if ($resOrigin.Output -match 'github\.com[:/]([^/]+/[^/.]+?)(?:\.git)?$') {
                $PipelineRepo = $Matches[1]
            }
        }
    }
}
if ([string]::IsNullOrWhiteSpace($PipelineRepo)) {
    $PipelineRepo = "OWNER/agentic-dev-pipeline"
}

# 1. Create clean project directories (NO engine code copied)
$WorkflowsDir = Join-Path $TargetDir ".github\workflows"
New-Item -ItemType Directory -Path $WorkflowsDir -Force | Out-Null
New-Item -ItemType Directory -Path (Join-Path $TargetDir "specs") -Force | Out-Null
New-Item -ItemType Directory -Path (Join-Path $TargetDir "graph") -Force | Out-Null
New-Item -ItemType Directory -Path (Join-Path $TargetDir ".zeroshot\plans") -Force | Out-Null
New-Item -ItemType Directory -Path (Join-Path $TargetDir ".pipeline-state\reviews") -Force | Out-Null

$templateSpecSrc = Join-Path $EngineRoot "specs\TEMPLATE_SPEC.md"
$templateSpecDst = Join-Path $TargetDir "specs\TEMPLATE_SPEC.md"
if ((Test-Path $templateSpecSrc) -and -not (Test-Path $templateSpecDst)) {
    Copy-Item -Path $templateSpecSrc -Destination $templateSpecDst -Force
}

# 2. Write pipeline.config.yaml (preserve existing on -Attach)
$cfgPath = Join-Path $TargetDir "pipeline.config.yaml"
if (-not (Test-Path $cfgPath)) {
    $cfgContent = @'
project_name: "__PROJECT_NAME__"
base_branch: "main"

pipeline:
  repo: "__PIPELINE_REPO__"
  ref: "__PIPELINE_REF__"
  caller_workflow_file: "app-factory.yml"

models:
  architect: "gemini-2.5-pro"
  spec_writer: "gemini-2.5-pro"
  team_composer: "gemini-2.5-pro"
  default_worker: "gemini-2.5-pro"
  default_qa: "gemini-2.5-flash"
  judge: "claude-sonnet-4-5"

team_limits:
  max_total_agents: 8
  max_parallel_workers: 3

orchestrator_context:
  soft_drain_tokens: 300000
  hard_cap_tokens: 400000
  max_receipt_chars: 2048

execution:
  max_retries: 3
  max_job_minutes: 25
  auto_merge_on_approve: true
  state_branch: "pipeline-state"
  worker_max_steps: 20

verification:
  verifier_mode: "zeroshot_cli"
  fallback_to_claude_direct: true
  min_approve_score: 80
  judge_backend: "antigravity_internal"
  antigravity_judge_model: "Claude Sonnet 5.5 (thinking)"
  fallback_to_anthropic_api: true
  fallback_to_deepseek_api: true
  deepseek_judge_model: "deepseek-reasoner"
'@
    $cfgContent = $cfgContent.Replace("__PROJECT_NAME__", $ProjectName).Replace("__PIPELINE_REPO__", $PipelineRepo).Replace("__PIPELINE_REF__", $PipelineRef)
    Set-Content -Path $cfgPath -Value $cfgContent -Encoding UTF8
}

# 3. Write thin GitHub Actions caller workflows (single-quoted here-strings preserve ${{ ... }})
$appFactoryWorkflow = @'
name: "App Factory: Autonomous Build Loop"

on:
  pull_request:
    types: [closed]
    branches: [main]
  workflow_dispatch:
    inputs:
      action:
        description: "Action: run-next | approve-and-run | retry"
        required: false
        default: "run-next"
        type: string
      node_id:
        description: "Node ID to retry when action=retry"
        required: false
        default: ""
        type: string
      window_index:
        description: "Elephant window sequence hint"
        required: false
        default: "1"
        type: string
  schedule:
    - cron: "*/30 * * * *"

permissions:
  contents: write
  pull-requests: write
  issues: write
  actions: write

jobs:
  app-factory:
    if: >
      github.event_name != 'pull_request' ||
      (github.event.pull_request.merged == true && github.event.pull_request.head.ref == 'spec/init')
    uses: __PIPELINE_REPO__/.github/workflows/reusable-autonomous-loop.yml@__PIPELINE_REF__
    with:
      action: ${{ github.event_name == 'pull_request' && 'approve-and-run' || inputs.action || 'run-next' }}
      node_id: ${{ inputs.node_id || '' }}
      window_index: ${{ inputs.window_index || '1' }}
      pipeline_repo: __PIPELINE_REPO__
      pipeline_ref: __PIPELINE_REF__
      caller_workflow_file: app-factory.yml
    secrets:
      GEMINI_API_KEY: ${{ secrets.GEMINI_API_KEY }}
      ANTHROPIC_API_KEY: ${{ secrets.ANTHROPIC_API_KEY }}
      DEEPSEEK_API_KEY: ${{ secrets.DEEPSEEK_API_KEY }}
      PIPELINE_PAT: ${{ secrets.PIPELINE_PAT }}
'@
$appFactoryWorkflow = $appFactoryWorkflow.Replace("__PIPELINE_REPO__", $PipelineRepo).Replace("__PIPELINE_REF__", $PipelineRef)
Set-Content -Path (Join-Path $WorkflowsDir "app-factory.yml") -Value $appFactoryWorkflow -Encoding UTF8

$specWorkflow = @'
name: "App Factory: Phase 1 (Soul) Spec"

on:
  workflow_dispatch:
    inputs:
      idea:
        description: "Application idea / prompt for Phase 1 specification"
        required: true
        type: string
  issues:
    types: [labeled]

permissions:
  contents: write
  pull-requests: write
  issues: write

jobs:
  spec:
    if: github.event_name == 'workflow_dispatch' || github.event.label.name == 'new-app-spec'
    uses: __PIPELINE_REPO__/.github/workflows/reusable-spec-phase.yml@__PIPELINE_REF__
    with:
      idea: ${{ inputs.idea || format('{0} — {1}', github.event.issue.title, github.event.issue.body) }}
      pipeline_repo: __PIPELINE_REPO__
      pipeline_ref: __PIPELINE_REF__
    secrets:
      GEMINI_API_KEY: ${{ secrets.GEMINI_API_KEY }}
      ANTHROPIC_API_KEY: ${{ secrets.ANTHROPIC_API_KEY }}
      DEEPSEEK_API_KEY: ${{ secrets.DEEPSEEK_API_KEY }}
      PIPELINE_PAT: ${{ secrets.PIPELINE_PAT }}
'@
$specWorkflow = $specWorkflow.Replace("__PIPELINE_REPO__", $PipelineRepo).Replace("__PIPELINE_REF__", $PipelineRef)
Set-Content -Path (Join-Path $WorkflowsDir "app-factory-spec.yml") -Value $specWorkflow -Encoding UTF8

# 4. Create or append .gitignore entries without overwriting project rules
$gitignorePath = Join-Path $TargetDir ".gitignore"
$requiredIgnores = @(".pipeline-state/", ".worktrees/", ".zeroshot/runs/")
if (Test-Path $gitignorePath) {
    $existingLines = Get-Content -Path $gitignorePath -Encoding UTF8
    $missing = @($requiredIgnores | Where-Object { $existingLines -notcontains $_ })
    if ($missing.Count -gt 0) {
        $appendBlock = "`r`n# App Factory local runtime`r`n" + ($missing -join "`r`n")
        Add-Content -Path $gitignorePath -Value $appendBlock -Encoding UTF8
    }
} else {
    $newIgnore = @(
        "# App Factory local runtime",
        ".pipeline-state/",
        ".worktrees/",
        ".zeroshot/runs/",
        ".env",
        ".env.local"
    ) -join "`r`n"
    Set-Content -Path $gitignorePath -Value $newIgnore -Encoding UTF8
}

# 5. Seed initial state.json if absent
$stateFile = Join-Path $TargetDir ".pipeline-state\state.json"
if (-not (Test-Path $stateFile)) {
    $nowIso = (Get-Date).ToUniversalTime().ToString("yyyy-MM-ddTHH:mm:ssZ")
    $initialState = @{
        project_name = $ProjectName
        phase_label = "soul"
        spec_approved = $false
        bones_ready = $false
        graph = @{ project_name = $ProjectName; version = "1.0"; nodes = @() }
        roster = $null
        elephant = @{
            window_index = 1
            phase = "IDLE"
            session_context_tokens = 0
            soft_drain_tokens = 300000
            hard_cap_tokens = 400000
            active_minnows = @()
            rollover_history = @()
        }
        nodes = @{}
        token_usage = @{
            gemini = @{ input_tokens = 0; output_tokens = 0 }
            claude = @{ input_tokens = 0; output_tokens = 0 }
        }
        updated_at = $nowIso
    } | ConvertTo-Json -Depth 8
    Set-Content -Path $stateFile -Value $initialState -Encoding UTF8
}

# 6. Git init & orphan pipeline-state telemetry branch
Push-Location $TargetDir
try {
    $hadGit = Test-Path (Join-Path $TargetDir ".git")
    if (-not $hadGit) {
        git init -b main | Out-Null
    }
    if (-not (git config user.name)) { git config user.name "Agentic Pipeline" }
    if (-not (git config user.email)) { git config user.email "pipeline@users.noreply.github.com" }

    $headCheck = Invoke-GitQuiet -GitArgs @("rev-parse", "--verify", "HEAD")
    $hasHead = ($headCheck.ExitCode -eq 0)

    if (-not $hadGit -or -not $hasHead) {
        if (-not $hadGit) {
            git add -A
            git commit -m "chore: bootstrap App Factory project '$ProjectName'" | Out-Null
        } else {
            git add .github/workflows/app-factory.yml .github/workflows/app-factory-spec.yml pipeline.config.yaml .gitignore specs/TEMPLATE_SPEC.md
            git commit -m "chore: attach App Factory workflows & config for '$ProjectName'" | Out-Null
        }
    }

    $stateRefCheck = Invoke-GitQuiet -GitArgs @("show-ref", "--verify", "refs/heads/pipeline-state")
    if ($stateRefCheck.ExitCode -ne 0) {
        $wtPath = Join-Path $TargetDir ".git\pipeline-state-wt"
        if (Test-Path $wtPath) {
            Invoke-GitQuiet -GitArgs @("worktree", "remove", "--force", $wtPath) | Out-Null
            Remove-Item -Path $wtPath -Recurse -Force -ErrorAction SilentlyContinue
        }
        git worktree add --detach $wtPath | Out-Null
        Push-Location $wtPath
        try {
            git checkout --orphan pipeline-state | Out-Null
            Invoke-GitQuiet -GitArgs @("rm", "-rf", "--quiet", ".") | Out-Null
            Get-ChildItem -Force | Where-Object { $_.Name -ne ".git" } | Remove-Item -Recurse -Force
            Copy-Item -Path $stateFile -Destination (Join-Path $wtPath "state.json")
            New-Item -ItemType Directory -Path (Join-Path $wtPath "reviews") -Force | Out-Null
            Set-Content -Path (Join-Path $wtPath "events.jsonl") -Value "" -Encoding UTF8
            git add -A
            git commit -m "chore(pipeline-state): initialize telemetry branch" | Out-Null
        } finally {
            Pop-Location
            Invoke-GitQuiet -GitArgs @("worktree", "remove", "--force", $wtPath) | Out-Null
        }
    }

    if (-not [string]::IsNullOrWhiteSpace($RemoteUrl)) {
        $remotes = git remote
        if ($remotes -notcontains "origin") {
            git remote add origin $RemoteUrl
        }
    }
} finally {
    Pop-Location
}

Write-Output "App Factory attached cleanly to '$ProjectName' at: $TargetDir"
Write-Output "Central engine reference: $PipelineRepo@$PipelineRef"
if ($PipelineRepo -eq "OWNER/agentic-dev-pipeline") {
    Write-Warning "PipelineRepo is placeholder 'OWNER/agentic-dev-pipeline'. Push the central engine repo to GitHub and update 'pipeline.repo' in pipeline.config.yaml and .github/workflows/app-factory*.yml (or pass -PipelineRepo owner/agentic-dev-pipeline)."
}
Write-Output "Next: Open '$TargetDir' as workspace, run Soul spec phase, then push 'main' and 'pipeline-state' to GitHub."
