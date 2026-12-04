# Voice self-interruption and finality investigation

Status: investigation established the failure sequence; acoustic root cause is
still unproven. The owner subsequently approved an opt-in parallel Free
Flash-Lite finalization candidate. Neither latency nor echo cancellation has
passed live acceptance. Original implementation reviewed:
f49dfd259222c89c8812318c30cc1495ce1a9919.

## Evidence retained

User-operated lab: `E:\Jarvis\Temp\memory-v1-voice-gate-f49dfd25-edc5f3e7623143f49378299183ed4caf`.
Diagnostics run: `20261203T171409Z-5a9707`. Source evidence was read without
modifying the lab. The owner explicitly reports staying silent during playback.
Sealed session metadata was decrypted in memory, not uploaded or rewritten.

## Confirmed sequence (UTC)

| Time | Event |
| --- | --- |
| 17:15:00.937 | End of the real tourism question's last local speech segment. |
| 17:15:01.737 | Complete-looking input text arrives as an interim SDK event. |
| 17:15:03.135 | Answer generation completes, but input is still not canonical. |
| 17:15:11.666 | Stock SDK emits final input at turn completion. |
| 17:15:11.997 | Exact request scores as owner (0.6633, threshold 0.45). |
| 17:15:12.194 | `verified_context_reused`; existing answer is allowed in place. |
| 17:15:12.197 | Playback starts, 11.265 s after the question ends. |
| 17:15:14.883 | Local VAD reports a new speech segment while the owner is silent. |
| 17:15:16.662 | Original playback interrupted after 4.469 s. |
| 17:15:25.325 | Supposed input accepted as `Kathmandu ke alava`, matching the answer opening. |
| 17:15:25.523 | Speaker status unknown: only 1.18 s detected speech. |
| 17:15:25.525 | Private wake closes. Supposed input excluded from project history and learning. |
| 17:15:32.843 | Fresh system session records the exact neutral verification retry notice. |

The retry was therefore not an arbitrary new answer. The new same-context path
worked (no second tourism generation), but the latency improvement did not.
There is no confirmed unauthorized history admission or private read in this
evidence. Canonical recognition is not proof that a person actually spoke.

## Owning code and upstream contracts

- `media_devices_audio.py` opens input before output on the same MediaDevices
  object at 48 kHz/480 samples. `audio.py` enables AEC, NS, HPF and AGC.
- Installed LiveKit `rtc/media_devices.py` feeds actual output-callback PCM to
  the same APM's reverse stream. Input callback processes 10 ms capture frames.
  Device delays are derived from PortAudio input/output timestamps. The SDK
  silently catches reverse processing, capture processing and delay errors.
  Current logs do not establish that these calls succeeded on the real device.
- Current playback clearing keeps the physical output player/APM running. No
  evidence supports reintroducing earlier player teardown or queue surgery.
- Local VAD and provider generation-start events can both trigger interruption.
  A local VAD event occurred here, so a provider-only phantom-generation theory
  cannot explain the complete sequence by itself.
- Installed Google Gen AI 2.22.0 preserves `Transcription.finished`: offline
  wire-converter plus `_from_response` checks preserved None, False and True.
  The live log contains no `provider_finished` event. This does not prove the
  raw server never sent a flag, but gives no evidence of an earlier explicit
  final received by our handler. A model-copy parser experiment that bypassed
  `_from_response` was invalid and was not used for this conclusion.
- LiveKit Google 1.8.3 appends input text as interim and finalizes it at tool-call
  or generation teardown/turn completion. It closes output streams earlier at
  `generation_complete`. Thus held private playback can wait through the
  provider's simulated playback interval.
- Google documents input transcription as independent of model output. Neither
  output completion nor local silence certifies a final input transcript.
- This adapter explicitly rejects required/named `tool_choice`, falling back to
  auto. Forcing `prepare_project_turn` through that option is not a reliable fix.

Primary references:

- https://aistudio.google.com/api-reference/live
- https://docs.cloud.google.com/gemini-enterprise-agent-platform/reference/models/live-api
- https://github.com/livekit/python-sdks/blob/main/livekit-rtc/livekit/rtc/media_devices.py
- https://github.com/livekit/agents/blob/main/livekit-plugins/livekit-plugins-google/livekit/plugins/google/realtime/realtime_api.py

Upstream reports #8003, #7195 and #5408 describe related generation/finality
failures. They are comparisons, not proof of this run's root cause. This run had
no tool call during the tourism answer and used automatic activity detection;
the exact reported reproductions therefore do not match.

## What can and cannot be concluded

Self-echo or provider recognition of leaked playback is strongly supported by
the owner's silence, the overlapping local speech detection and the matching
phrase. The retained audio contains post-APM microphone utterances only, not
raw microphone, actual render PCM or APM error/delay telemetry. It cannot
distinguish failed APM processing, inadequate cancellation on this acoustic
path, or provider transcription behavior with certainty.

No speculative acoustic correction was made. Muting the microphone throughout
answers would remove genuine barge-in. Dropping text that resembles the answer
would also drop legitimate owner repetition. Treating interim text, silence or
output EOF as final would change exact-request authorization. Lowering speaker
thresholds would not repair echo cancellation. None is justified by this evidence.

## Bounded next diagnostic

Before another full acceptance checklist, repeat only the two Nepal questions
in a new isolated diagnostic run with acoustic speaker-to-microphone coupling
removed (a wired headset configured as the conversation output, with the same
48 kHz requirement). Keep the same commit and all speaker/consent gates. No
interruption while silent in this comparison would support an acoustic-path
failure; recurrence would require inspecting provider events and render/capture
timing, not assuming AEC is the only cause. Compare owner barge-in separately.

For a speaker-path code correction, collect aligned bounded actual render,
raw and processed capture plus APM delay/error counters under explicit lab
diagnostics. Existing utterance-only recordings are insufficient for a validated
AEC parameter change. Do not replace the established audio loop without that
evidence.

For dependable early private replies when this native stream omits early final
transcripts, a separately finalized input path or a provider-supported barrier
must be qualified. Selecting a new transcription model/provider or changing the
authorization contract is an architecture decision requiring agreement; it is
not an SDK boolean or prompt-only correction. No provider call, dependency
change, Paid evaluation, merge, production activation or CI polling was performed.

## Subsequent approved implementation and qualification

Local Whisper base decoded each clip in roughly 0.3–0.8 s but failed the Hindi
questions. Multilingual small took roughly 1.2–3.3 s in its initial runs and
also failed. An official English reference clip decoded correctly. Inspection
of installed sherpa-onnx 1.13.6 and upstream issue #3964 identified per-token
UTF-8 stripping; a separate known six-token-per-second cap can truncate Hindi.
Offline compatibility experiments with byte-preserving tokens and more audio
padding still did not produce accurate questions (and could take 5.8 s). Both
candidates were rejected. No library or runtime model was replaced. Model
assets and experiments are in the ignored workspace qualification directory;
retained voice recordings were read in memory, never uploaded for qualification.

The owner approved adding opt-in Free Flash-Lite parallel transcription. The
candidate requires independently completed transcription plus strict agreement
with the exact still-current native pending input. Mismatch, uncertainty, new
speech, stale request/transport or closure retain the existing protected path.
Speaker/consent and lab tool restrictions remain unchanged. No agent-operated
cloud trial was performed; this path needs user-operated accuracy/latency tests.

`python -m jarvis.voice.acoustic_probe` now provides the missing bounded offline
physical evidence. It is a separate user-operated test, not a claim to have
fixed the acoustic path. Use a fresh output directory, stop the voice lab first,
and stay silent during the quiet synthetic signal. Summary JSON is readable;
PCM and callback timings remain DPAPI sealed locally.

Verification on 2026-12-04: full offline suite 5,799 passed, 20 skipped in
782.36 s; focused suite 125 passed, plus the additional positive lab-wiring
regression. Ruff lint/format and Windows PowerShell launcher parsing passed.
Independent source review found no remaining blocker after numeric-preservation,
native-final deduplication and failed/cancelled usage-audit corrections. The full
run retained four dependency Python-version warnings and the previously observed
unawaited disclosure-verification coroutine warning in the speaker-evidence
candidate test. No live result is inferred from these checks.
