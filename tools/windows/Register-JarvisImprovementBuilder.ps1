<#
.SYNOPSIS
  One-time setup of the JARVIS self-improvement builder on this PC.

.DESCRIPTION
  Owner decisions 25 Dec 2026: the coding agent runs locally first; it may
  investigate, fix on separate branches, run tests and open DRAFT pull
  requests without waiting; nothing is merged without the owner.

  This script:
    1. checks Claude Code (claude) and the GitHub CLI (gh) are installed and
       signed in, and pip-audit is available in the JARVIS environment;
    2. registers a Windows scheduled task "JARVIS Improvement Builder" that
       runs daily at 03:30 (and when the PC wakes if it was asleep then):
       one fix attempt, then one security check. At most 2 attempts a day.

  Run it once from an ordinary (not elevated) PowerShell:
    powershell -ExecutionPolicy Bypass -File E:\Jarvis\App\tools\windows\Register-JarvisImprovementBuilder.ps1

  Remove the task:  Unregister-ScheduledTask -TaskName "JARVIS Improvement Builder"
  Run it now:       Start-ScheduledTask -TaskName "JARVIS Improvement Builder"
  Attempts so far:  E:\Jarvis\App\.venv\Scripts\python.exe -m jarvis.improvement.builder status
#>
param(
    [string]$Repo = "E:\Jarvis\App",
    [string]$At = "03:30"
)

$ErrorActionPreference = "Stop"
$python = Join-Path $Repo ".venv\Scripts\python.exe"
$ok = $true

function Check($label, [scriptblock]$test, $fix) {
    try { $result = & $test } catch { $result = $false }
    if ($result) { Write-Host "[OK  ] $label" }
    else { Write-Host "[TODO] $label -> $fix" -ForegroundColor Yellow; $script:ok = $false }
}

Check "JARVIS Python environment" { Test-Path $python } "install JARVIS at $Repo first"
Check "Claude Code installed (claude)" { [bool](Get-Command claude -ErrorAction SilentlyContinue) } `
    "npm install -g @anthropic-ai/claude-code   (then run 'claude' once and sign in with your Claude account)"
Check "GitHub CLI installed (gh)" { [bool](Get-Command gh -ErrorAction SilentlyContinue) } `
    "winget install --id GitHub.cli"
Check "GitHub CLI signed in" { gh auth status *> $null; $LASTEXITCODE -eq 0 } "gh auth login"
Check "pip-audit in the JARVIS environment" { & $python -m pip_audit --version *> $null; $LASTEXITCODE -eq 0 } `
    "$python -m pip install pip-audit"
Check "git name and email set (for the builder's commits)" {
    [bool](git -C $Repo config user.email) -and [bool](git -C $Repo config user.name)
} 'git config --global user.name "Your Name"; git config --global user.email "you@example.com"'

if (-not $ok) {
    Write-Host "`nFix the TODO lines above, then run this script again." -ForegroundColor Yellow
    exit 1
}

$command = "Set-Location '$Repo'; `$env:PYTHONPATH='src'; " +
    "& '$python' -m jarvis.improvement.builder run --repo '$Repo'; " +
    "& '$python' -m jarvis.improvement.builder run --repo '$Repo' --security"
$action = New-ScheduledTaskAction -Execute "powershell.exe" `
    -Argument "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -Command `"$command`"" `
    -WorkingDirectory $Repo
$trigger = New-ScheduledTaskTrigger -Daily -At $At
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -ExecutionTimeLimit (New-TimeSpan -Hours 3) `
    -DontStopOnIdleEnd -AllowStartIfOnBatteries
Register-ScheduledTask -TaskName "JARVIS Improvement Builder" -Action $action -Trigger $trigger `
    -Settings $settings -Description "JARVIS self-improvement: one fix attempt and one security check a day; draft PRs only." `
    -Force | Out-Null
Write-Host "`nScheduled: 'JARVIS Improvement Builder' daily at $At (runs when the PC is next on if missed)."
Write-Host "Draft pull requests appear on GitHub; JARVIS tells you when one is ready for review."
