# Acoustic probe and parallel-input qualification

These are isolated diagnostics and a latency candidate, not completed voice
acceptance. The self-interruption defect remains open until physical acoustic
evidence supports a correction. Do not merge or activate production from these
results. The owner monitors CI; no agent CI waiting is required.

## First: offline acoustic probe

Stop JARVIS and the voice lab with Ctrl+C. Use the exact published review SHA
as `$c`; keep the installed checkout and retained labs unchanged. This creates
a separate worktree and a new evidence directory, without cloud requests or
memory access. Stay silent while the quiet synthetic signal plays.

```powershell
$ErrorActionPreference = 'Stop'
$repo = 'E:\Jarvis\App'
# Set $c to the exact full published review SHA before continuing.
if ($c -notmatch '^[0-9a-f]{40}$') { throw 'Exact commit required' }
git -C $repo fetch origin claude/slice1-review-20261127
if ($LASTEXITCODE -ne 0) { throw 'Fetch failed' }
git -C $repo cat-file -e ($c + '^{commit}')
if ($LASTEXITCODE -ne 0) { throw 'Commit unavailable' }

$probe = Join-Path 'E:\Jarvis\Temp' ('acoustic-probe-' + [guid]::NewGuid().ToString('N'))
$source = Join-Path $probe 'source'
$evidence = Join-Path $probe 'evidence'
git -C $repo worktree add --detach $source $c
if ($LASTEXITCODE -ne 0) { throw 'Probe worktree creation failed' }

$oldPythonPath = $env:PYTHONPATH
try {
    $env:PYTHONPATH = Join-Path $source 'src'
    & (Join-Path $repo '.venv\Scripts\python.exe') -X utf8 `
        -m jarvis.voice.acoustic_probe `
        --input-device 'name:Microphone (Lenovo Performance Audio)|hostapi:Windows WASAPI' `
        --output-device 'name:VG34WQML5A (NVIDIA High Definition Audio)|hostapi:Windows WASAPI' `
        --output-dir $evidence
    if ($LASTEXITCODE -ne 0) { throw 'Probe failed; keep partial evidence' }
} finally {
    $env:PYTHONPATH = $oldPythonPath
    Write-Host "Evidence retained: $evidence"
}
Get-Content -LiteralPath (Join-Path $evidence 'summary.json')
```

The selectors above are the endpoints confirmed by the retained failure log.
If those endpoints changed, select the current explicit 48 kHz conversation
endpoints; do not silently fall back to another host API. This standalone
Python invocation needs no PowerShell execution-policy change.

Share the summary first. Keep `raw.wav.sealed`, `processed.wav.sealed`,
`render.wav.sealed` and `timing.json.sealed` in the evidence directory. They
are bounded and Windows-DPAPI sealed for this account; no plaintext microphone
WAV is written. Recordings permit local analysis if the summary is insufficient.
Error counts, delay ranges and render similarity are measurements, not identity
checks or a pass verdict. A quiet synthetic probe does not certify real speech
cancellation, double-talk handling or private voice acceptance.

## Conversation-level acoustic follow-up

For the controlled follow-up after the quiet-probe analysis, add
`--conversation-check` to the standalone acoustic-probe command. Stay silent
initially, then read the displayed sentence at each of the two `NOW` prompts.
The first is over the test signal; the second is after it stops. This mode
records raw owner speech for gain-quality comparison, uses a conversation-level
broadband signal, and seals up to 30 seconds per stream locally. It makes no
cloud calls and does not change the runtime's audio configuration. See
`2026-12-04-acoustic-probe-results.md` for the measured reasons for this step.

Review that physical evidence before the parallel-input voice qualification.

## Later: approved parallel-input candidate

After reviewing acoustic evidence, create a fresh ordinary fictional memory
lab using the pinned launchers at the same SHA. Add `-ParallelInput` to:

```powershell
& (Join-Path $scripts 'Start-JarvisProjectVoiceLab.ps1') `
    -RepoRoot $repo -Commit $c -LabRoot $lab -ResumeLab `
    -PersonalContext -PersonalLearning -SpeakerEvidence `
    -RecordDiagnostics -ParallelInput
```

This explicitly adds bounded audio transcription through the existing Free
Gemini Flash-Lite path, with Paid fallback disabled. It does not install models,
change the provider, modify tools, lower speaker thresholds or change Hello.
At most 12 parallel requests per wake, at most 25 s audio per request, 8 s call
timeout, no automatic retry. Normal production and baseline labs are unchanged.

First qualify only the two Nepal questions from the retained failure, staying
silent during each answer. Measure actual first audible speech from the end of
each question, plus any interruption or words lost. Require a completed matching
parallel result before native turn completion, with existing owner verification
and no replacement generation. Exact mismatches/uncertain transcriptions keep
the protected native path and may retain its delay; record that as a limitation.

Then test a genuine owner interruption and another speaker's private follow-up.
No parallel completion may borrow earlier ownership or survive a new speech
activity, transport switch or closing wake. Complete consent refusal/deletion,
readback and restart checks only after these timing/acoustic cases pass.

Retain console, `voice-lab.jsonl`, `voice-usage.jsonl`, the new
`voice-input-usage.jsonl` and the diagnostics run. The last file records attempt
and terminal events with a shared attempt id; missing token counts after error
or cancellation mean unknown usage, not zero. It contains no transcript/audio.
