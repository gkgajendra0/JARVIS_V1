# Acoustic measurements and next controlled recording

The owner confirmed both quiet probes were silent and the monitor's test signal
was audible. Original evidence directories remain unchanged:

- `E:\Jarvis\Temp\acoustic-probe-7dfee058abba4e71b6a229ef24c2ef7e\evidence`
- `E:\Jarvis\Temp\acoustic-probe-293bdda5752845b78aa488a7fc763076\evidence`

| Measurement | First probe | Second probe |
| --- | --- | --- |
| Capture/render/delay processing errors | 0/0/0 | 0/0/0 |
| Delay supplied to APM | 0–9 ms | 0–9 ms |
| Raw microphone RMS | -57.12 dBFS | -51.23 dBFS |
| Processed microphone RMS | -43.06 dBFS | -37.81 dBFS |
| Render RMS | -35.27 dBFS | -35.28 dBFS |
| Whole-record raw/render match lag | 331 ms | 355 ms |

Windowed matches were roughly 350–378 ms. These are measured waveform/callback
lags, not verified APM calibration values. Processing completed successfully,
but that does not establish cancellation quality. Gain increased total capture
energy by roughly 13–14 dB; this is not proof that gain control alone caused
the original voice interruption.

## Offline checks performed without hardware or cloud calls

Raw capture, actual render and callback timings were unsealed only in memory
and replayed through the installed native APM. Experiments stay in the ignored
workspace correction directory; source evidence was not overwritten.

- Adding 0–400 ms to the supplied stream delay did not consistently remove the
  coherent residual. A fixed 355 ms compensation is therefore not justified.
- Delaying render-reference submission likewise did not establish a dependable
  correction. No reference buffering was added to the conversation runtime.
- Disabling software gain reduced output level markedly, including all other
  microphone content. Quiet-only recordings cannot establish that ordinary
  owner speech and barge-in would still work, so gain was not disabled.
- Controlled synthetic echoes at 50/100/350 ms were suppressed by approximately
  48–54 dB with native AEC, versus no suppression with AEC off. The installed
  native processor is capable of cancellation; the physical-path root cause
  remains unproven.

The quiet sweep's whole-record RMS was approximately 19 dB below the retained
tourism answer's render RMS. A more representative excitation and raw owner
speech are needed before selecting an audio-setting correction.

## Conversation-level diagnostic option

`--conversation-check` adds an explicit user-operated recording mode. The old
quiet sweep remains the default. The new mode uses deterministic broadband
150–3500 Hz excitation, peak 20,000 PCM (below the retained reply's 26,307 peak),
and console prompts. It keeps the same AEC/NS/HPF/AGC processing configuration.

1. Stay silent initially for echo-only measurement.
2. At the first `NOW`, read the displayed Nepal question over the signal.
3. At the second `NOW`, repeat the same question after the signal has stopped.

It takes approximately 25 seconds and makes no cloud calls. Up to 30 seconds
per stream are retained under the existing DPAPI purpose. Phase windows and
raw/processed/render PCM remain sealed. The summary adds separate echo-only,
overlapping-speech and post-playback speech measurements. Phase labels describe
the instructions, not verified speaker identity or any memory authority.

Native APM with the production processing flags suppressed a controlled 350 ms
echo of this broadband signal by approximately 59 dB. A regression requires
at least 20 dB. The diagnostic/audio subset passed 18 tests, lint and format
checks passed, and independent source review found no blocker. These are
offline checks, not physical echo acceptance.

Only the probe and its tests change in this step. The parallel-transcription
candidate, conversation audio loop, owner thresholds, consent and production
configuration remain unchanged. The owner monitors hosted CI manually.
