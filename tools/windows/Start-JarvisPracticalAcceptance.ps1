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
    [switch]$ChromeProbe,
    # A/B: disable startup prewarm (uroman, OPA/audit, app catalogue, winapp, UIA).
    [switch]$NoPrewarm,
    # A/B: Gemini end-of-speech silence in ms (default 800; 400-1200).
    [ValidateRange(400, 1200)][int]$EndpointMs = 0,
    # Explicit Hands thinking levels (default: model default).
    [ValidateSet("", "minimal", "low", "medium", "high")][string]$RouteThinking = "",
    [ValidateSet("", "minimal", "low", "medium", "high")][string]$PlanThinking = "",
    # A/B: let a single-request realtime hint replace the semantic routing call.
    [switch]$HintRouting,
    # A/B (owner decision pending, default OFF): reuse one Windows Hello verification
    # across wake sessions while the same Windows session stays unlocked.
    [switch]$RuntimeOwnerTrust,
    # Observation-only local ASR next to Gemini, e.g. "vosk:E:\Models\vosk-model-small-hi-0.22".
    [string]$AsrShadow = "",
    # Planner-only benchmark (no execution): thinking levels x routing modes.
    [switch]$PlannerBenchmark,
    # Standalone read-only planner diagnostic (no voice/Hello/execution; ~15 paced
    # Gemini requests). Writes planner-recommendation.json only on evidence.
    [switch]$PlannerDiagnostic,
    # Ignore planner-recommendation.json for this run.
    [switch]$NoPlannerRecommendation,
    # Bounded PAID Hands planner benchmark (JARVIS_GEMINI_PAID_API_KEY only; no
    # voice/Hello/execution). Prints the maximum cost first and sends nothing
    # unless -PaidMaxUsd covers it. -PaidDryRun only prints the plan and maximum.
    [switch]$PaidPlannerBenchmark,
    [ValidateRange(0.0, 5.0)][double]$PaidMaxUsd = 0,
    [switch]$PaidDryRun,
    [ValidateRange(1, 3)][int]$PaidRepeat = 2,
    # Owner-reviewed INR per USD for the pricing candidate file (optional).
    [ValidateRange(0.0, 200.0)][double]$InrPerUsd = 0,
    # OWNER-AUTHORIZED isolated paid Hands qualification (this lab only): paid
    # fallback for Hands planning only (Gemini Live stays free-only), lab budget
    # with daily/monthly caps, reviewed pricing. Step 1 runs the scripted
    # production-routing qualification (no execution); step 2 the voice acceptance
    # with Authority/OPA unchanged; step 3 the consolidated report.
    [switch]$PaidHandsQualification,
    # Real-provider schema acceptance probe (paid credential, -PaidMaxUsd approval).
    [switch]$PlannerSchemaProbe,
    # With -PlannerSchemaProbe: every route group's shortlist, not only the four
    # shortlists rejected on 15 Dec.
    [switch]$PlannerSchemaProbeAll,
    # Lab budget reconciliation: no value lists uncertain reservations; values are
    # passed to tools\windows\paid_budget_reconcile.py (e.g. "--budget-id","X").
    [switch]$PaidReconcile,
    [string[]]$PaidReconcileArgs = @(),
    [ValidateRange(1.0, 1000.0)][double]$PaidDailyCapInr = 50,
    [ValidateRange(1.0, 1000.0)][double]$PaidMonthlyCapInr = 200,
    [ValidateRange(1.0, 1000.0)][double]$PaidCeilingInr = 200,
    [string]$PaidPricingFile = "",
    # Scripted qualification only (skip the voice step).
    [switch]$SkipVoice,
    # With -PaidHandsCases: continue into the voice step after the targeted cases
    # (still stops before voice when planning is blocked or the cases fail).
    [switch]$ThenVoice,
    # Targeted scripted qualification only (e.g. "g07,g08,g09"); never starts voice.
    [ValidatePattern('^$|^[a-z0-9]{1,8}(,[a-z0-9]{1,8}){0,39}$')][string]$PaidHandsCases = "",
    # With -PaidHandsQualification: physical Hands from exact text (no audio) after the
    # scripted cases; real execution and Windows Hello prompts. Stops before voice on
    # failure. -HandsTextCases selects cases (e.g. "t02,t03").
    [switch]$HandsText,
    [ValidatePattern('^$|^[a-z0-9]{1,8}(,[a-z0-9]{1,8}){0,39}$')][string]$HandsTextCases = "",
    [string]$BenchmarkLevels = "default,minimal,low",
    # Record the fictional ASR prompt set into this directory.
    [string]$RecordAsrPrompts = "",
    # Offline ASR benchmark over recordings; engines separated by ';'.
    [string]$AsrBenchmarkRecordings = "",
    [string]$AsrEngines = ""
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
$envNames = "PYTHONPATH", "PYTHONNOUSERSITE", "JARVIS_LOCAL_BARGE_IN_FALLBACK", "JARVIS_PLAYER_BACKLOG_BOUND",
    "JARVIS_STARTUP_PREWARM", "JARVIS_GEMINI_SILENCE_MS", "JARVIS_HANDS_ROUTE_THINKING_LEVEL",
    "JARVIS_HANDS_PLAN_THINKING_LEVEL", "JARVIS_ASR_SHADOW_ENGINE", "JARVIS_HANDS_HINT_ROUTING",
    "JARVIS_RUNTIME_OWNER_TRUST", "JARVIS_COMTYPES_GEN_DIR", "JARVIS_HANDS_DIAGNOSTICS",
    "JARVIS_HANDS_PLANNER_TRANSPORT"
foreach ($name in $envNames) {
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
    if ($RecordAsrPrompts) {
        & $python -X utf8 (Join-Path $source "tools\asr_benchmark\record_prompts.py") --out $RecordAsrPrompts
        return
    }
    if ($AsrBenchmarkRecordings) {
        if (-not $AsrEngines) { throw "Give -AsrEngines, e.g. 'vosk:E:\Models\vosk-model-small-hi-0.22;whisper:small:cpu'." }
        $engineArgs = @()
        foreach ($engine in $AsrEngines.Split(";")) { if ($engine.Trim()) { $engineArgs += @("--engine", $engine.Trim()) } }
        $out = Join-Path $resolvedLab ("asr-benchmark-" + (Get-Date -Format "yyyyMMdd-HHmmss") + ".md")
        & $python -X utf8 (Join-Path $source "tools\asr_benchmark\benchmark.py") --recordings $AsrBenchmarkRecordings @engineArgs --out $out
        if ($LASTEXITCODE -eq 0) { Start-Process $out }
        return
    }
    if ($PlannerDiagnostic) {
        & $python -X utf8 (Join-Path $source "tools\windows\practical_acceptance_lab.py") --source $source --profile $profile --commit $Commit --run-label planner-diagnostic --planner-diagnostic $resolvedLab
        $latest = Get-ChildItem -Path $resolvedLab -Filter "planner-diagnostic-*.md" | Sort-Object LastWriteTime | Select-Object -Last 1
        if ($latest) { Write-Host "Report: $($latest.FullName)"; Start-Process $latest.FullName }
        $rec = Join-Path $resolvedLab "planner-recommendation.json"
        if (Test-Path $rec) { Write-Host "Recommendation (lab only):"; Get-Content $rec } else { Write-Host "No configuration met the production deadlines; no recommendation written." }
        return
    }
    $paidLabArgs = @()
    if ($PlannerSchemaProbe -and ($PaidHandsQualification -or $PaidPlannerBenchmark)) {
        throw "-PlannerSchemaProbe runs on its own; nothing was started."
    }
    if ($PaidHandsQualification) {
        if (-not [Environment]::GetEnvironmentVariable("JARVIS_GEMINI_PAID_API_KEY", "Process") -and -not [Environment]::GetEnvironmentVariable("JARVIS_GEMINI_PAID_API_KEY", "User")) {
            throw "JARVIS_GEMINI_PAID_API_KEY is not set; nothing enabled or sent."
        }
        $inv = [Globalization.CultureInfo]::InvariantCulture
        $paidLabArgs = @("--paid-daily-cap-inr", $PaidDailyCapInr.ToString($inv), "--paid-monthly-cap-inr", $PaidMonthlyCapInr.ToString($inv), "--paid-ceiling-inr", $PaidCeilingInr.ToString($inv))
        if ($PaidPricingFile) { $paidLabArgs += @("--paid-pricing", [IO.Path]::GetFullPath($PaidPricingFile)) }
        if ($PaidHandsCases) { $paidLabArgs += @("--paid-hands-cases", $PaidHandsCases); if (-not $ThenVoice) { $SkipVoice = $true } }
        if ($PaidReconcile) {
            $argsFile = Join-Path $resolvedLab ("paid-reconcile-" + (Get-Date -Format "yyyyMMdd-HHmmss") + ".json")
            ConvertTo-Json -InputObject @($PaidReconcileArgs) -Compress | Set-Content -Path $argsFile -Encoding UTF8
            Push-Location $source
            try {
                & $python -X utf8 (Join-Path $source "tools\windows\practical_acceptance_lab.py") --source $source --profile $profile --commit $Commit --run-label "paid-reconcile" --paid-reconcile $argsFile @paidLabArgs
                $code = $LASTEXITCODE
            } finally { Pop-Location }
            if ($code -ne 0) { throw "Paid budget reconciliation exit code $code." }
            return
        }
        $env:JARVIS_COMTYPES_GEN_DIR = Join-Path $profile "comtypes-gen"
        Write-Host "STEP 1/3: scripted paid-Hands qualification through the production routing path (no execution)."
        Write-Host ("Spending bounded by lab caps: daily Rs {0}, monthly Rs {1}, lifetime Rs {2}." -f $PaidDailyCapInr, $PaidMonthlyCapInr, $PaidCeilingInr)
        Push-Location $source
        try {
            & $python -X utf8 (Join-Path $source "tools\windows\practical_acceptance_lab.py") --source $source --profile $profile --commit $Commit --run-label ("paid-hands-scripted-" + (Get-Date -Format "yyyyMMdd-HHmmss")) --paid-hands-qualification $resolvedLab @paidLabArgs
            if ($LASTEXITCODE -eq 4) { throw "Planning is globally blocked (see the scripted report); stopped before voice. Files retained." }
            if ($LASTEXITCODE -ne 0) { throw "Scripted paid-Hands qualification failed; files retained." }
        } finally { Pop-Location }
        $scripted = Get-ChildItem -Path $resolvedLab -Filter "paid-hands-qualification-*.md" | Sort-Object LastWriteTime | Select-Object -Last 1
        if ($scripted) { Write-Host "Scripted report: $($scripted.FullName)" }
        if ($HandsText) {
            Write-Host ""
            Write-Host "STEP 2/3: physical Hands from exact text (no audio). Real routing, planning, grounding, Authority/OPA, permits, Windows execution and verification. Approve Windows Hello when it asks; keep hands off the keyboard otherwise."
            $textArgs = @()
            if ($HandsTextCases) { $textArgs = @("--hands-text-cases", $HandsTextCases) }
            Push-Location $source
            try {
                & $python -X utf8 (Join-Path $source "tools\windows\practical_acceptance_lab.py") --source $source --profile $profile --commit $Commit --run-label ("hands-text-" + (Get-Date -Format "yyyyMMdd-HHmmss")) --hands-text-acceptance $resolvedLab @paidLabArgs @textArgs
                $textCode = $LASTEXITCODE
            } finally { Pop-Location }
            $textReport = Get-ChildItem -Path $resolvedLab -Recurse -Filter "hands-text-acceptance.md" | Sort-Object LastWriteTime | Select-Object -Last 1
            if ($textReport) { Write-Host "Text acceptance report: $($textReport.FullName)" }
            if ($textCode -ne 0) { if ($textReport) { Start-Process $textReport.FullName }; throw "Physical Hands text acceptance did not pass (exit $textCode); stopped before voice. Files retained." }
            if (-not $ThenVoice) { if ($textReport) { Start-Process $textReport.FullName }; return }
        }
        if ($SkipVoice) { if ($scripted) { Start-Process $scripted.FullName }; return }
        Write-Host ""
        Write-Host "STEP 3/3: voice acceptance with paid Hands (Live stays free-only). Speak the checklist in docs\PAID_HANDS_LAB_2026-12-13.md, then Ctrl+C."
        $NoPlannerRecommendation = $true
        $RunLabel = "paid-hands-voice"
    }
    if ($PlannerSchemaProbe) {
        if (-not [Environment]::GetEnvironmentVariable("JARVIS_GEMINI_PAID_API_KEY", "Process") -and -not [Environment]::GetEnvironmentVariable("JARVIS_GEMINI_PAID_API_KEY", "User")) {
            throw "JARVIS_GEMINI_PAID_API_KEY is not set; nothing sent."
        }
        $probeArgs = @("-X", "utf8", (Join-Path $source "tools\windows\practical_acceptance_lab.py"), "--source", $source, "--profile", $profile, "--commit", $Commit, "--run-label", "planner-schema-probe", "--planner-schema-probe", $resolvedLab)
        if ($PaidMaxUsd -gt 0) { $probeArgs += @("--paid-max-usd", $PaidMaxUsd.ToString([Globalization.CultureInfo]::InvariantCulture)) }
        if ($PaidDryRun) { $probeArgs += "--paid-dry-run" }
        if ($PlannerSchemaProbeAll) { $probeArgs += "--planner-schema-probe-all" }
        Push-Location $source
        try { & $python @probeArgs; $code = $LASTEXITCODE } finally { Pop-Location }
        if ($code -eq 3) { Write-Host "Nothing was sent: re-run with -PaidMaxUsd at least the maximum shown above." }
        if ($code -eq 5) { Write-Host "A current planner schema was NOT accepted by the provider: do not run the acceptance test." }
        $latest = Get-ChildItem -Path $resolvedLab -Filter "planner-schema-probe-*.md" -ErrorAction SilentlyContinue | Sort-Object LastWriteTime | Select-Object -Last 1
        if ($latest -and -not $PaidDryRun) { Write-Host "Report: $($latest.FullName)"; Start-Process $latest.FullName }
        if ($code -ne 0) { throw "Planner schema probe exit code $code." }
        return
    }
    if ($PaidPlannerBenchmark) {
        $paidArgs = @("-X", "utf8", (Join-Path $source "tools\windows\practical_acceptance_lab.py"), "--source", $source, "--profile", $profile, "--commit", $Commit, "--run-label", "paid-planner-benchmark", "--paid-planner-benchmark", $resolvedLab, "--paid-repeat", "$PaidRepeat")
        if ($PaidMaxUsd -gt 0) { $paidArgs += @("--paid-max-usd", $PaidMaxUsd.ToString([Globalization.CultureInfo]::InvariantCulture)) }
        if ($PaidDryRun) { $paidArgs += "--paid-dry-run" }
        if ($InrPerUsd -gt 0) { $paidArgs += @("--inr-per-usd", $InrPerUsd.ToString([Globalization.CultureInfo]::InvariantCulture)) }
        & $python @paidArgs
        $code = $LASTEXITCODE
        if ($code -eq 3) { Write-Host "Nothing was sent: re-run with -PaidMaxUsd at least the maximum shown above." }
        $latest = Get-ChildItem -Path $resolvedLab -Filter "paid-planner-benchmark-*.md" -ErrorAction SilentlyContinue | Sort-Object LastWriteTime | Select-Object -Last 1
        if ($latest -and -not $PaidDryRun -and $code -eq 0) { Write-Host "Report: $($latest.FullName)"; Start-Process $latest.FullName }
        $rec = Join-Path $resolvedLab "paid-planner-recommendation.json"
        if ($code -eq 0 -and -not $PaidDryRun) {
            if (Test-Path $rec) { Write-Host "Paid planner evidence (production unchanged):"; Get-Content $rec } else { Write-Host "No paid configuration qualified; do not enable paid Hands fallback." }
        }
        return
    }
    if ($PlannerBenchmark) {
        $out = Join-Path $resolvedLab ("planner-benchmark-" + (Get-Date -Format "yyyyMMdd-HHmmss") + ".md")
        & $python -X utf8 (Join-Path $source "tools\windows\practical_acceptance_lab.py") --source $source --profile $profile --commit $Commit --run-label planner-benchmark --planner-benchmark $out --benchmark-levels $BenchmarkLevels
        if ($LASTEXITCODE -eq 0) { Start-Process $out }
        return
    }
    if ($ChromeProbe) {
        & $python -X utf8 (Join-Path $source "tools\windows\chrome_uia_probe.py")
        Write-Host "Chrome probe exit code: $LASTEXITCODE (0 = read-only shape qualified; capability remains disabled)"
        return
    }
    $env:JARVIS_LOCAL_BARGE_IN_FALLBACK = $(if ($LocalBargeIn) { "1" } else { "0" })
    $env:JARVIS_PLAYER_BACKLOG_BOUND = $(if ($NoBacklogBound) { "0" } else { "1" })
    $env:JARVIS_STARTUP_PREWARM = $(if ($NoPrewarm) { "0" } else { "1" })
    $env:JARVIS_GEMINI_SILENCE_MS = $(if ($EndpointMs -gt 0) { "$EndpointMs" } else { $null })
    $env:JARVIS_HANDS_ROUTE_THINKING_LEVEL = $(if ($RouteThinking) { $RouteThinking } else { $null })
    $env:JARVIS_HANDS_PLAN_THINKING_LEVEL = $(if ($PlanThinking) { $PlanThinking } else { $null })
    $env:JARVIS_ASR_SHADOW_ENGINE = $(if ($AsrShadow) { $AsrShadow } else { $null })
    $env:JARVIS_HANDS_HINT_ROUTING = $(if ($HintRouting) { "1" } else { "0" })
    $env:JARVIS_RUNTIME_OWNER_TRUST = $(if ($RuntimeOwnerTrust) { "1" } else { "0" })
    # comtypes wrappers are generated inside the lab, never in the installed Python.
    $env:JARVIS_COMTYPES_GEN_DIR = Join-Path $profile "comtypes-gen"
    # Lab-only, content-free explanation of every rejected Live proposal.
    $env:JARVIS_HANDS_DIAGNOSTICS = "1"
    $stamp = Get-Date -Format "yyyyMMdd-HHmmss"
    $arguments = @(
        "-X", "utf8", (Join-Path $source "tools\windows\practical_acceptance_lab.py"),
        "--source", $source, "--profile", $profile, "--commit", $Commit,
        "--run-label", ("{0}-{1}" -f $RunLabel, $stamp)
    )
    if ($DirectAudio) { $arguments += "--direct-audio" }
    if ($PaidHandsQualification) { $arguments += @("--paid-hands") + $paidLabArgs }
    $recommendation = Join-Path $resolvedLab "planner-recommendation.json"
    if ((Test-Path $recommendation) -and -not $NoPlannerRecommendation) {
        $arguments += @("--planner-recommendation", $recommendation)
    }
    Push-Location $source
    try { & $python @arguments; if ($LASTEXITCODE -ne 0) { throw "Lab run failed; its files are retained." } }
    finally {
        Pop-Location
        if ($PaidHandsQualification) {
            # STEP 3/3 is written by the lab process itself (also after Ctrl+C).
            $report = Get-ChildItem -Path $resolvedLab -Filter "paid-hands-acceptance-report-*.md" -ErrorAction SilentlyContinue | Sort-Object LastWriteTime | Select-Object -Last 1
            if ($report) { Write-Host "STEP 3/3 consolidated report: $($report.FullName)"; Start-Process $report.FullName }
            else { Write-Warning "No consolidated report was written; see the lab folder." }
        }
    }
} finally {
    foreach ($name in $saved.Keys) { [Environment]::SetEnvironmentVariable($name, $saved[$name], "Process") }
    $after = (& $git -C $RepoRoot rev-parse HEAD).Trim()
    if ($after -ne $installedHead) { Write-Warning "Installed checkout HEAD changed during the run: $installedHead -> $after" }
    Write-Host "Lab retained: $resolvedLab  (installed runtime HEAD: $after)"
}
