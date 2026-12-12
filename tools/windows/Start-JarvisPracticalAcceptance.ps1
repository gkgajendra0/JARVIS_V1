# Windows practical stability acceptance (W1-W8). Exact local commit only: no fetch,
# install, merge, activation or change to E:\Jarvis\App's checkout or production
# profile/memory. Each commit gets its own detached worktree and lab profile; every
# run writes its own timestamped JSONL log for the stage report.
[CmdletBinding()]
param(
    [string]$RepoRoot = "E:\Jarvis\App",
    [Parameter(Mandatory=$true)][ValidatePattern('^[0-9a-f]{40}$')][string]$Commit,
    [Parameter(Mandatory=$true)][ValidateNotNullOrEmpty()][string]$LabRoot,
    # Short label for this run, e.g. "cand-default", "cand-direct", "base-default".
    [ValidatePattern('^[A-Za-z0-9._-]{1,40}$')][string]$RunLabel = "run",
    # Opt-in comparison renderer (default stays the MediaDevices OutputPlayer).
    [switch]$DirectAudio,
    # Lab-only qualification of the local barge-in fallback (default off).
    [switch]$LocalBargeIn,
    # A/B: disable the OutputPlayer backlog bound to compare with the candidate.
    [switch]$NoBacklogBound,
    # Summarise every acceptance-*.jsonl of this lab (no voice run, no model call).
    [switch]$Report,
    # Read-only native Chrome UIA shape probe (no invoke, capability stays off).
    [switch]$ChromeProbe
)
Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"
$git = (Get-Command git -ErrorAction Stop).Source
$python = Join-Path $RepoRoot ".venv\Scripts\python.exe"
if (-not (Test-Path $python -PathType Leaf)) { throw "Existing Python unavailable; nothing installed." }
& $git -C $RepoRoot cat-file -e ($Commit + '^{commit}')
if ($LASTEXITCODE -ne 0) { throw "Exact commit is not local. Fetch it explicitly first; no implicit network retry." }
$installedHead = (& $git -C $RepoRoot rev-parse HEAD).Trim()
$resolvedLab = [IO.Path]::GetFullPath($LabRoot)
$source = Join-Path $resolvedLab ("source-" + $Commit.Substring(0, 12))
$profile = Join-Path $resolvedLab ("profile-" + $Commit.Substring(0, 12))
if (-not (Test-Path $resolvedLab)) { New-Item -ItemType Directory -Path $resolvedLab | Out-Null }
if (-not (Test-Path $source)) {
    & $git -C $RepoRoot worktree add --detach $source $Commit
    if ($LASTEXITCODE -ne 0) { throw "Isolated worktree creation failed." }
}
$actual = (& $git -C $source rev-parse HEAD).Trim()
if ($actual -ne $Commit) { throw "Worktree is at $actual, not the frozen commit." }

$saved = @{}
foreach ($name in "PYTHONPATH", "PYTHONNOUSERSITE", "JARVIS_LOCAL_BARGE_IN_FALLBACK", "JARVIS_PLAYER_BACKLOG_BOUND") {
    $saved[$name] = [Environment]::GetEnvironmentVariable($name, "Process")
}
try {
    $env:PYTHONPATH = Join-Path $source "src"
    $env:PYTHONNOUSERSITE = "1"
    if ($Report) {
        $logs = @(Get-ChildItem -Path $resolvedLab -Recurse -Filter "acceptance-*.jsonl" | ForEach-Object FullName)
        if ($logs.Count -eq 0) { throw "No acceptance logs in this lab yet." }
        $out = Join-Path $resolvedLab "practical-acceptance-report.md"
        & $python -X utf8 (Join-Path $source "tools\windows\practical_acceptance_report.py") @logs --out $out
        if ($LASTEXITCODE -ne 0) { throw "Report failed." }
        Start-Process $out
        return
    }
    if ($ChromeProbe) {
        & $python -X utf8 (Join-Path $source "tools\windows\chrome_uia_probe.py")
        Write-Host "Chrome probe exit code: $LASTEXITCODE (0 = read-only shape qualified; capability remains disabled)"
        return
    }
    $env:JARVIS_LOCAL_BARGE_IN_FALLBACK = $(if ($LocalBargeIn) { "1" } else { "0" })
    $env:JARVIS_PLAYER_BACKLOG_BOUND = $(if ($NoBacklogBound) { "0" } else { "1" })
    $stamp = Get-Date -Format "yyyyMMdd-HHmmss"
    $arguments = @(
        "-X", "utf8", (Join-Path $source "tools\windows\practical_acceptance_lab.py"),
        "--source", $source, "--profile", $profile, "--commit", $Commit,
        "--run-label", ("{0}-{1}" -f $RunLabel, $stamp)
    )
    if ($DirectAudio) { $arguments += "--direct-audio" }
    Push-Location $source
    try { & $python @arguments; if ($LASTEXITCODE -ne 0) { throw "Lab run failed; its files are retained." } }
    finally { Pop-Location }
} finally {
    foreach ($name in $saved.Keys) { [Environment]::SetEnvironmentVariable($name, $saved[$name], "Process") }
    $after = (& $git -C $RepoRoot rev-parse HEAD).Trim()
    if ($after -ne $installedHead) { Write-Warning "Installed checkout HEAD changed during the run: $installedHead -> $after" }
    Write-Host "Lab retained: $resolvedLab  (installed runtime HEAD: $after)"
}
