# Live note-timing probe: does Gemini Live use a memory note that arrives while
# the owner is still speaking? Windows text-to-speech speaks three fictional
# questions (16 kHz WAVs made here); each is streamed to Gemini 3.8 Live with
# daily JARVIS's turn detection: no note, the note before the audio, and a
# single recall(question) tool answered with the note. -Repeat 2 (default)
# runs every case twice: 18 short sessions, about four minutes, existing
# GOOGLE_API_KEY (free tier). Exact local commit only: no
# install, merge, activation or change to E:\Jarvis\App's checkout, profile or
# memory. Fictional data only.
[CmdletBinding()]
param(
    [string]$RepoRoot = "E:\Jarvis\App",
    [Parameter(Mandatory=$true)][ValidatePattern('^[0-9a-f]{40}$')][string]$Commit,
    [string]$LabRoot = "E:\Jarvis\Temp\live-note-probe",
    [ValidateRange(1, 60)][int]$Pause = 4,
    [ValidateRange(1, 5)][int]$Repeat = 2,
    [ValidatePattern('^[a-z,]{1,40}$')][string]$Modes = "none,before,tool"
)
Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"
function Fail([string]$message) { throw "PROBE STOPPED: $message" }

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
$audio = Join-Path $out "audio"
New-Item -ItemType Directory -Force -Path $resolvedLab, $out, $audio | Out-Null
if (-not (Test-Path $source)) {
    & $git -C $RepoRoot worktree add --detach $source $Commit
    if ($LASTEXITCODE -ne 0) { Fail "Isolated worktree creation failed." }
}
$head = (& $git -C $source rev-parse HEAD).Trim()
if ($head -ne $Commit) { Fail "Worktree is at $head, not $Commit." }

$src = Join-Path $source "src"
$runner = Join-Path $source "tools\windows\live_note_probe.py"
$bootstrap = "import sys, runpy; sys.argv.pop(0); sys.path.insert(0, sys.argv.pop(0)); runpy.run_path(sys.argv[0], run_name='__main__')"
$cases = & $python -X utf8 -c $bootstrap $src $runner --print-cases
if ($LASTEXITCODE -ne 0) { Fail "Could not list the probe questions." }

Add-Type -AssemblyName System.Speech
$format = New-Object System.Speech.AudioFormat.SpeechAudioFormatInfo(
    16000,
    [System.Speech.AudioFormat.AudioBitsPerSample]::Sixteen,
    [System.Speech.AudioFormat.AudioChannel]::Mono
)
foreach ($line in $cases) {
    $parts = $line -split '\|', 2
    if ($parts.Count -ne 2) { continue }
    $speaker = New-Object System.Speech.Synthesis.SpeechSynthesizer
    try {
        $speaker.SetOutputToWaveFile((Join-Path $audio ($parts[0] + ".wav")), $format)
        $speaker.Speak($parts[1])
    } finally {
        $speaker.Dispose()
    }
}
Write-Host "Live note probe: candidate $Commit; questions spoken by Windows TTS into $audio"
Write-Host "Fictional questions only; nothing is executed and no memory is read or written."
& $python -X utf8 -c $bootstrap $src $runner --audio-dir $audio --out $out --pause $Pause --repeat $Repeat --modes $Modes
if ($LASTEXITCODE -ne 0) { Fail "Probe run failed (exit $LASTEXITCODE). Output kept in $out" }
$after = (& $git -C $RepoRoot rev-parse HEAD).Trim()
Write-Host "Installed JARVIS unchanged: $($after -eq $installedHead) (HEAD $after)"
Write-Host "Send this file: $(Join-Path $out 'report.md')"
