# Context memory, phase 0, experiment 1: the correct-evidence oracle.
# Asks the fictional development questions with the correct memory note already
# supplied, on Flash-Lite, Gemini 3.5 Flash and Gemini 3.8 Live (note delivered
# before the question, as the planned context engine would), and probes whether
# Gemini Live bills earlier turns again. Uses the existing GOOGLE_API_KEY.
# Exact local commit only: no install, merge, activation or change to
# E:\Jarvis\App's checkout, profile or memory. Fictional data only; the
# held-out owner is not asked.
[CmdletBinding()]
param(
    [string]$RepoRoot = "E:\Jarvis\App",
    [Parameter(Mandatory=$true)][ValidatePattern('^[0-9a-f]{40}$')][string]$Commit,
    [string]$LabRoot = "E:\Jarvis\Temp\context-oracle",
    [string]$Models = "flash-lite,flash,live",
    [ValidateRange(1, 60)][int]$Interval = 5,
    [ValidatePattern('^$|^[A-Za-z0-9,]{1,400}$')][string]$Questions = ""
)
Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"
function Fail([string]$message) { throw "ORACLE STOPPED: $message" }

$git = (Get-Command git -ErrorAction Stop).Source
$python = Join-Path $RepoRoot ".venv\Scripts\python.exe"
if (-not (Test-Path $python -PathType Leaf)) { Fail "Existing Python unavailable; nothing installed." }
& $git -C $RepoRoot cat-file -e ($Commit + '^{commit}')
if ($LASTEXITCODE -ne 0) { Fail "Exact commit is not local. Fetch the branch first." }
$installedHead = (& $git -C $RepoRoot rev-parse HEAD).Trim()
if (-not $env:GOOGLE_API_KEY) {
    $env:GOOGLE_API_KEY = [Environment]::GetEnvironmentVariable("GOOGLE_API_KEY", "User")
}
if (-not $env:GOOGLE_API_KEY) { Fail "GOOGLE_API_KEY is not set for this Windows user." }

$resolvedLab = [IO.Path]::GetFullPath($LabRoot)
$source = Join-Path $resolvedLab ("source-" + $Commit.Substring(0, 12))
$out = Join-Path $resolvedLab ("run-" + (Get-Date -Format "yyyyMMdd-HHmmss"))
New-Item -ItemType Directory -Force -Path $resolvedLab, $out | Out-Null
if (-not (Test-Path $source)) {
    & $git -C $RepoRoot worktree add --detach $source $Commit
    if ($LASTEXITCODE -ne 0) { Fail "Isolated worktree creation failed." }
}
$head = (& $git -C $source rev-parse HEAD).Trim()
if ($head -ne $Commit) { Fail "Worktree is at $head, not $Commit." }

Write-Host "Context oracle: candidate $Commit, models $Models, $Interval s between calls."
Write-Host "Fictional questions only; nothing is executed and no memory is read or written."
$src = Join-Path $source "src"
$argsList = @("--out", $out, "--models", $Models, "--interval", "$Interval", "--billing-probe")
if ($Questions) { $argsList += @("--questions", $Questions) }
$runner = Join-Path $source "tools\windows\context_oracle.py"
& $python -X utf8 -c "import sys, runpy; sys.argv.pop(0); sys.path.insert(0, sys.argv.pop(0)); runpy.run_path(sys.argv[0], run_name='__main__')" $src $runner @argsList
if ($LASTEXITCODE -ne 0) { Fail "Oracle run failed (exit $LASTEXITCODE). Output kept in $out" }
$after = (& $git -C $RepoRoot rev-parse HEAD).Trim()
Write-Host "Installed JARVIS unchanged: $($after -eq $installedHead) (HEAD $after)"
Write-Host "Send this file: $(Join-Path $out 'report.md')"
