# HCU Hands acceptance: one consolidated owner-machine run for the HCU desktop
# engine candidate. Exact local commit only: no install, merge, activation or
# change to E:\Jarvis\App's checkout or production profile/memory. The verified
# HCU bundle is used read-only from its folder; the engine daemon runs on a
# lab-only socket and is stopped at the end.
#
#   STEP 1  compatibility + candidate + HCU bundle provenance checks
#   STEP 2  model-free physical qualification (real Authority/OPA, real HCU,
#           real Notepad/Calculator fixtures, no model)        -> stage1 report
#   STEP 3  Gemini Live voice qualification (speak the checklist, Ctrl+C)
#                                                               -> voice report
[CmdletBinding()]
param(
    [string]$RepoRoot = "E:\Jarvis\App",
    [Parameter(Mandatory=$true)][ValidatePattern('^[0-9a-f]{40}$')][string]$Commit,
    [string]$LabRoot = "E:\Jarvis\Temp\hcu-hands-acceptance",
    [string]$HcuBundle = "E:\Jarvis\Temp\HCU-Lab\bundle",
    [switch]$SkipVoice
)
Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"
$HcuCommit = "3dce91a97018837ea4bf5522924e6851ec2cb4a0"

function Fail([string]$message) { throw "ACCEPTANCE STOPPED: $message" }
# SHA-256 with CRLF folded to LF: the CI-built bundle was checked out on Windows
# (autocrlf), the vendored copy keeps upstream LF bytes; content must be equal.
function Get-LfSha256([string]$path) {
    $bytes = [IO.File]::ReadAllBytes($path)
    $out = New-Object System.IO.MemoryStream
    for ($i = 0; $i -lt $bytes.Length; $i++) {
        if ($bytes[$i] -eq 13 -and ($i + 1) -lt $bytes.Length -and $bytes[$i + 1] -eq 10) { continue }
        $out.WriteByte($bytes[$i])
    }
    $sha = [Security.Cryptography.SHA256]::Create()
    try { return ([BitConverter]::ToString($sha.ComputeHash($out.ToArray())) -replace "-", "").ToLowerInvariant() }
    finally { $sha.Dispose(); $out.Dispose() }
}

# ---- STEP 1: compatibility, candidate and provenance ------------------------
Write-Host "STEP 1/3: compatibility, candidate commit and HCU bundle provenance"
$git = (Get-Command git -ErrorAction Stop).Source
$python = Join-Path $RepoRoot ".venv\Scripts\python.exe"
if (-not (Test-Path $python -PathType Leaf)) { Fail "Existing Python unavailable; nothing installed." }
$pyVersion = (& $python -c "import sys; print('.'.join(map(str, sys.version_info[:3])))").Trim()
$build = [Environment]::OSVersion.Version.Build
if ($build -lt 22000) { Fail "Windows 11 is required (build $build)." }
& $git -C $RepoRoot cat-file -e ($Commit + '^{commit}')
if ($LASTEXITCODE -ne 0) { Fail "Exact commit is not local. Fetch the candidate branch first; no implicit network access." }
$installedHead = (& $git -C $RepoRoot rev-parse HEAD).Trim()
$installedStatus = (& $git -C $RepoRoot status --porcelain) -join "`n"

$resolvedLab = [IO.Path]::GetFullPath($LabRoot)
$source = Join-Path $resolvedLab ("source-" + $Commit.Substring(0, 12))
$profile = Join-Path $resolvedLab ("profile-" + $Commit.Substring(0, 12))
$evidence = Join-Path $resolvedLab ("evidence-" + (Get-Date -Format "yyyyMMdd-HHmmss"))
New-Item -ItemType Directory -Force -Path $resolvedLab, $evidence | Out-Null
if (-not (Test-Path $source)) {
    & $git -C $RepoRoot worktree add --detach $source $Commit
    if ($LASTEXITCODE -ne 0) { Fail "Isolated worktree creation failed." }
}
$actual = (& $git -C $source rev-parse HEAD).Trim()
if ($actual -ne $Commit) { Fail "Worktree is at $actual, not the candidate commit." }

$bundle = [IO.Path]::GetFullPath($HcuBundle)
$hcuExe = Join-Path $bundle "bin\computer-use.exe"
$required = @(
    "bin\computer-use.exe", "bin\computer-use-windows-provider.exe",
    "bin\computer-use-input-ack.dll", "sdk\python\hcu_sdk\__init__.py",
    "sdk\python\hcu_sdk\_windows_socket.py", "build-manifest.json"
)
foreach ($item in $required) {
    if (-not (Test-Path (Join-Path $bundle $item) -PathType Leaf)) { Fail "HCU bundle file missing: $item" }
}
$hashes = [ordered]@{}
Get-ChildItem -Path $bundle -Recurse -File | Sort-Object FullName | ForEach-Object {
    $hashes[$_.FullName.Substring($bundle.Length + 1)] = (Get-FileHash -Algorithm SHA256 $_.FullName).Hash.ToLowerInvariant()
}
$manifestText = Get-Content -Raw (Join-Path $bundle "build-manifest.json")
$manifestNamesCommit = $manifestText.Contains($HcuCommit) -or $manifestText.Contains($HcuCommit.Substring(0, 7))
if (-not $manifestNamesCommit) { Fail "build-manifest.json does not name HCU revision $HcuCommit." }
# The vendored SDK must be byte-identical to its pinned upstream files, and the
# bundle's SDK must have the same content (line endings aside).
$vendoredDir = Join-Path $source "src\jarvis\third_party\hcu_sdk"
$vendored = Get-Content -Raw (Join-Path $vendoredDir "PROVENANCE.json") | ConvertFrom-Json
$sdkLineEndings = "lf"
foreach ($name in "__init__.py", "_windows_socket.py") {
    $expected = $vendored.files.$name
    $local = (Get-FileHash -Algorithm SHA256 (Join-Path $vendoredDir $name)).Hash.ToLowerInvariant()
    if ($local -ne $expected) { Fail "Vendored SDK $name in the worktree is not the pinned upstream file ($local vs $expected)." }
    $bundlePath = Join-Path $bundle "sdk\python\hcu_sdk\$name"
    $bundledLf = Get-LfSha256 $bundlePath
    if ($bundledLf -ne $expected) { Fail "Bundle SDK $name differs in content from the pinned upstream file ($bundledLf vs $expected)." }
    if ($hashes["sdk\python\hcu_sdk\$name"] -ne $expected) { $sdkLineEndings = "crlf (Windows checkout)" }
}
$socketDir = Join-Path ([IO.Path]::GetTempPath()) "jhcuacc"
$socket = Join-Path $socketDir "d.sock"
if ([Text.Encoding]::UTF8.GetByteCount($socket) -gt 107) { Fail "Socket path is too long for Windows AF_UNIX: $socket" }
$hcuVersion = ""
try { $hcuVersion = (& $hcuExe version | Out-String).Trim() } catch { Fail "The HCU executable does not run: $_" }
$provenance = [ordered]@{
    candidate_commit = $Commit
    installed_head = $installedHead
    python = $pyVersion
    windows_build = $build
    powershell = $PSVersionTable.PSVersion.ToString()
    hcu_revision = $HcuCommit
    hcu_version_output = $hcuVersion
    bundle = $bundle
    bundle_sha256 = $hashes
    socket = $socket
    bundle_sdk_line_endings = $sdkLineEndings
}
$provenance | ConvertTo-Json -Depth 5 | Set-Content -Encoding UTF8 (Join-Path $evidence "provenance.json")
Write-Host "  candidate $Commit, Python $pyVersion, Windows build $build, HCU $HcuCommit (SDK content matches; bundle line endings: $sdkLineEndings)"
if ($pyVersion -ne "3.11.9") { Write-Warning "Python $pyVersion differs from the qualified 3.11.9." }

# ---- isolated environment ---------------------------------------------------
$saved = @{}
$envNames = "PYTHONPATH", "PYTHONNOUSERSITE", "JARVIS_HANDS_DESKTOP_ENGINE", "JARVIS_HCU_BIN",
    "JARVIS_HCU_SOCKET", "JARVIS_HANDS_SILENT_INTERACTIVE", "JARVIS_HANDS_INTERACTIVE_UI",
    "JARVIS_COMTYPES_GEN_DIR", "JARVIS_HANDS_DIAGNOSTICS", "JARVIS_STARTUP_PREWARM",
    "JARVIS_OWNER_VERIFICATION"
foreach ($name in $envNames) { $saved[$name] = [Environment]::GetEnvironmentVariable($name, "Process") }
$stage1Code = $null
try {
    $env:PYTHONPATH = Join-Path $source "src"
    $env:PYTHONNOUSERSITE = "1"
    $env:JARVIS_HANDS_DESKTOP_ENGINE = "hcu"
    $env:JARVIS_HCU_BIN = $hcuExe
    $env:JARVIS_HCU_SOCKET = $socket
    $env:JARVIS_HANDS_SILENT_INTERACTIVE = "1"
    $env:JARVIS_HANDS_INTERACTIVE_UI = "0"
    $env:JARVIS_COMTYPES_GEN_DIR = Join-Path $profile "comtypes-gen"
    $env:JARVIS_HANDS_DIAGNOSTICS = "1"
    $env:JARVIS_STARTUP_PREWARM = "1"
    # Owner decision: hands-free, no Windows Hello; consequential steps need a spoken yes.
    $env:JARVIS_OWNER_VERIFICATION = "spoken"
    $lab = Join-Path $source "tools\windows\practical_acceptance_lab.py"

    # ---- STEP 2: model-free physical qualification ---------------------------
    Write-Host ""
    Write-Host "STEP 2/3: model-free physical qualification. Notepad (a new fixture file) and Calculator will open and be operated. No Windows Hello prompt is expected (hands-free mode); keep hands off the keyboard and mouse until STEP 3 (the mouse pointer moves once, for the picture-click check)."
    Push-Location $source
    try {
        & $python -X utf8 $lab --source $source --profile $profile --commit $Commit --run-label ("hcu-stage1-" + (Get-Date -Format "yyyyMMdd-HHmmss")) --hcu-hands-acceptance $evidence
        $stage1Code = $LASTEXITCODE
    } finally { Pop-Location }
    $stage1 = Join-Path $evidence "hcu-hands-stage1.md"
    if (Test-Path $stage1) { Write-Host "Stage 1 report: $stage1" }
    if ($stage1Code -ne 0) {
        if (Test-Path $stage1) { Start-Process $stage1 }
        Fail "Stage 1 did not pass (exit $stage1Code); stopped before voice. Evidence retained in $evidence"
    }
    if ($SkipVoice) { Start-Process $stage1; return }

    # ---- STEP 3: Gemini Live voice qualification -----------------------------
    Write-Host ""
    Write-Host "STEP 3/3: voice. Wake JARVIS and speak the checklist in docs\HCU_HANDS_INTEGRATION_2026-12-15.md (section 'Voice checklist'), one line at a time. Press Ctrl+C when done."
    Push-Location $source
    try {
        & $python -X utf8 $lab --source $source --profile $profile --commit $Commit --run-label ("hcu-voice-" + (Get-Date -Format "yyyyMMdd-HHmmss"))
    } finally { Pop-Location }
} finally {
    # Voice report from this lab's logs (also after Ctrl+C), then cleanup.
    if ($stage1Code -eq 0 -and -not $SkipVoice) {
        Push-Location $source
        try {
            & $python -X utf8 (Join-Path $source "tools\windows\hcu_hands_acceptance.py") --out-dir $resolvedLab --voice-report
            $voiceReport = Join-Path $resolvedLab "hcu-hands-voice-report.md"
            if (Test-Path $voiceReport) {
                Copy-Item $voiceReport $evidence
                Write-Host "Voice report: $(Join-Path $evidence 'hcu-hands-voice-report.md')"
            }
        } catch { Write-Warning "Voice report failed: $_" } finally { Pop-Location }
    }
    if (Test-Path $hcuExe) {
        try { & $hcuExe daemon stop --socket $socket | Out-Null } catch { Write-Warning "HCU daemon stop: $_" }
    }
    foreach ($name in $saved.Keys) { [Environment]::SetEnvironmentVariable($name, $saved[$name], "Process") }
    $afterHead = (& $git -C $RepoRoot rev-parse HEAD).Trim()
    $afterStatus = (& $git -C $RepoRoot status --porcelain) -join "`n"
    $unchanged = ($afterHead -eq $installedHead) -and ($afterStatus -eq $installedStatus)
    [ordered]@{ installed_head_before = $installedHead; installed_head_after = $afterHead; installed_tree_unchanged = $unchanged } |
        ConvertTo-Json | Set-Content -Encoding UTF8 (Join-Path $evidence "installed-state.json")
    if (-not $unchanged) { Write-Warning "Installed checkout changed during the run: $installedHead -> $afterHead" }
    Write-Host "Installed JARVIS unchanged: $unchanged (HEAD $afterHead)"
    Write-Host "Evidence: $evidence"
    Write-Host "Close the Notepad fixture tab WITHOUT saving and close Calculator when you are done."
}
