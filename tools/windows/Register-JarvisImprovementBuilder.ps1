<#
.SYNOPSIS
  JARVIS self-improvement builder on this PC: checks, isolation acceptance,
  and (only with the owner's explicit approval) activation.

.DESCRIPTION
  Owner instructions 25 Dec 2026: the coding agent runs on this PC first, in
  genuine isolation; the scheduled builder is NOT activated until isolated
  acceptance on this physical PC has passed and the owner approves.

  The coding agent and every candidate check run in throwaway Docker
  containers (Docker Desktop, WSL2 engine; works on Windows Home). They never
  see E:\Jarvis, JARVIS's data, this user's home folder or credentials; tests
  have no network, the agent reaches only the Claude API, installs reach only
  the Python package index.

  Steps (each is a separate run of this script):
    1. no switch      : check what is installed; changes nothing.
    2. -SaveToken     : store the two builder tokens, encrypted (DPAPI) for this
                        Windows user: the coding agent's Claude token (from
                        'claude setup-token') and the builder's OWN GitHub token
                        (a separate GitHub account, fine-grained, this repository
                        only: Contents + Pull requests read/write). Never the
                        owner's GitHub login: the builder refuses to publish as
                        the owner, so it can never approve anything.
    3. -Acceptance    : the consolidated acceptance, bound to this exact builder
                        and sandbox image: isolation probes for every network
                        mode, the privacy canary, and one real run (real Claude
                        Code, clean dependency install + rescan, sandboxed tests,
                        publication of a draft pull request that is then
                        closed). Writes acceptance.json.
    4. -Activate      : only while the acceptance matches the current builder,
                        and only when the owner types ACTIVATE: registers the
                        daily task (03:30). Any later change to the builder,
                        sandbox or scanner pauses it until acceptance is re-run.

  Remove later:  Unregister-ScheduledTask -TaskName "JARVIS Improvement Builder"
                 and delete "%LOCALAPPDATA%\JARVIS\builder\activated".
#>
param(
    [string]$Repo = "E:\Jarvis\App",
    [string]$At = "03:30",
    [switch]$SaveToken,
    [switch]$Acceptance,
    [switch]$Activate
)

$ErrorActionPreference = "Stop"
$python = Join-Path $Repo ".venv\Scripts\python.exe"
$builderRoot = Join-Path $env:LOCALAPPDATA "JARVIS\builder"
$tokenFile = Join-Path $builderRoot "claude-token.dpapi"
$acceptanceFile = Join-Path $builderRoot "acceptance.json"
New-Item -ItemType Directory -Force -Path $builderRoot | Out-Null
$ok = $true

function Check($label, [scriptblock]$test, $fix) {
    try { $result = & $test } catch { $result = $false }
    if ($result) { Write-Host "[OK  ] $label" }
    else { Write-Host "[TODO] $label -> $fix" -ForegroundColor Yellow; $script:ok = $false }
}

$githubTokenFile = Join-Path $builderRoot "github-token.dpapi"

function Save-Secret($prompt, $file) {
    $secure = Read-Host $prompt -AsSecureString
    $secure | ConvertFrom-SecureString | Set-Content -Path $file -Encoding ascii
    Write-Host "Saved, encrypted for this Windows user only: $file"
}

function Use-Tokens {
    $secure = Get-Content $tokenFile | ConvertTo-SecureString
    $env:JARVIS_BUILDER_CLAUDE_TOKEN = [System.Net.NetworkCredential]::new('', $secure).Password
    $secure = Get-Content $githubTokenFile | ConvertTo-SecureString
    $env:JARVIS_BUILDER_GITHUB_TOKEN = [System.Net.NetworkCredential]::new('', $secure).Password
}

if ($SaveToken) {
    Write-Host "1) Run 'claude setup-token' in another window, sign in, then paste the token."
    Save-Secret "Claude token for the coding agent" $tokenFile
    Write-Host "2) Paste the fine-grained token of the builder's own GitHub account"
    Write-Host "   (repository: this one only; permissions: Contents + Pull requests read/write)."
    Save-Secret "Builder GitHub token (NOT your own account)" $githubTokenFile
    exit 0
}

Check "JARVIS Python environment" { Test-Path $python } "install JARVIS at $Repo first"
Check "Docker Desktop running with Linux containers" {
    (docker info --format "{{.OSType}}" 2>$null) -eq "linux"
} "install Docker Desktop (WSL2 engine), start it, then run this again"
Check "pip-audit in the JARVIS environment (daily security scan)" {
    & $python -m pip_audit --version *> $null; $LASTEXITCODE -eq 0
} "$python -m pip install pip-audit"
Check "Builder tokens saved (Claude + the builder's own GitHub account)" {
    (Test-Path $tokenFile) -and (Test-Path $githubTokenFile)
} "install Claude Code (npm install -g @anthropic-ai/claude-code), then run this script with -SaveToken"

if (-not $ok) {
    Write-Host "`nFix the TODO lines above, then run this script again." -ForegroundColor Yellow
    exit 1
}

if ($Acceptance) {
    Write-Host "`nConsolidated builder acceptance (first run builds the sandbox image; ~30-60 min)..."
    Use-Tokens
    $env:PYTHONPATH = Join-Path $Repo "src"
    Set-Location $Repo
    & $python -m jarvis.improvement.builder acceptance --repo $Repo
    if ($LASTEXITCODE -eq 0) {
        Write-Host "`nBuilder acceptance PASSED for this builder version. Results: $acceptanceFile" -ForegroundColor Green
    } else {
        Write-Host "`nBuilder acceptance FAILED. Nothing was activated. Results: $acceptanceFile" -ForegroundColor Red
    }
    exit $LASTEXITCODE
}

if ($Activate) {
    $env:PYTHONPATH = Join-Path $Repo "src"
    & $python -m jarvis.improvement.builder check-acceptance --repo $Repo
    if ($LASTEXITCODE -ne 0) {
        Write-Host "The acceptance on this PC does not match this builder. Run with -Acceptance first." -ForegroundColor Red
        exit 1
    }
    $answer = Read-Host "Type ACTIVATE to let the builder run daily at $At (draft pull requests only)"
    if ($answer -cne "ACTIVATE") { Write-Host "Not activated."; exit 1 }

    $run = Join-Path $builderRoot "Run-Builder.ps1"
    @"
`$ErrorActionPreference = 'Continue'
`$secure = Get-Content '$tokenFile' | ConvertTo-SecureString
`$env:JARVIS_BUILDER_CLAUDE_TOKEN = [System.Net.NetworkCredential]::new('', `$secure).Password
`$secure = Get-Content '$githubTokenFile' | ConvertTo-SecureString
`$env:JARVIS_BUILDER_GITHUB_TOKEN = [System.Net.NetworkCredential]::new('', `$secure).Password
`$env:PYTHONPATH = '$Repo\src'
Set-Location '$Repo'
& '$python' -m jarvis.improvement.builder run --repo '$Repo'
& '$python' -m jarvis.improvement.builder run --repo '$Repo' --security
"@ | Set-Content -Path $run -Encoding utf8

    $action = New-ScheduledTaskAction -Execute "powershell.exe" `
        -Argument "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$run`"" -WorkingDirectory $Repo
    $trigger = New-ScheduledTaskTrigger -Daily -At $At
    $settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -ExecutionTimeLimit (New-TimeSpan -Hours 3) `
        -DontStopOnIdleEnd -AllowStartIfOnBatteries
    Register-ScheduledTask -TaskName "JARVIS Improvement Builder" -Action $action -Trigger $trigger `
        -Settings $settings -Force `
        -Description "JARVIS self-improvement in Docker isolation: one fix attempt and one security check a day; draft PRs only." | Out-Null
    Set-Content -Path (Join-Path $builderRoot "activated") -Value (Get-Date -Format s)
    Write-Host "Activated: 'JARVIS Improvement Builder' daily at $At." -ForegroundColor Green
    exit 0
}

Write-Host "`nAll prerequisites are in place. Next: run this script with -Acceptance."
