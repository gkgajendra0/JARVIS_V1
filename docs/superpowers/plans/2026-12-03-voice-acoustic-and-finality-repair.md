# Acoustic echo and finalized-input repair

Goal: repair the retained f49dfd25 acceptance failures without weakening
authorization, muting normal full-duplex audio or relying on optional tool calls.

Implementation proceeds in this checkout on the existing review branch. No
production activation, main merge, Paid evaluation or CI polling. Earlier labs
are read only. Local model qualification uses existing sherpa-onnx, downloaded
public model assets and in-memory decryption of retained recordings; audio is
never sent to another service.

- [x] Trace retained console and sealed metadata through source and SDK code.
- [x] Verify SDK wire parsing preserves explicit final flags.
- [x] Benchmark multilingual Whisper base locally; reject it because the two
  real Hindi questions are recognized incorrectly despite sub-second decoding.
- [x] Qualify multilingual Whisper small for accuracy and latency. Reject the
  candidate if it is inaccurate; do not integrate an unqualified transcription
  source into speaker/consent authority.
- [x] Add a tested local acoustic probe that records bounded actual render,
  raw and processed capture with APM errors/delays. Existing recordings lack
  these measurements, so guessing device-specific AEC settings is not justified.
- [x] Resolve the supported implementation choice using measured evidence.
  A separately finalized request must be bound to exact audio and cannot lend
  authority to another native-provider request or a later speech segment.
- [x] Run relevant regressions and lint; get independent review of any runtime
  change. Full offline suite: 5,799 passed, 20 skipped in 782.36 s. Focused
  suite: 125 passed, plus the additional positive lab-wiring regression.
- [x] Publish the review commit and CI link without waiting for hosted CI:
  `ae703699df8d3249487866a40d47f0919c29b96e`.

An acoustic probe that needs physical playback remains user-operated. Offline
SDK tests and local ASR are distinct from a real-device acceptance result.

The owner explicitly selected existing Free Gemini Flash-Lite parallel
transcription after both local Whisper candidates failed the Hindi qualification.
See `../specs/2026-12-04-parallel-input-and-acoustic-probe.md` for exact binding,
agreement, usage and isolation requirements. No local ASR is integrated.

The acoustic defect remains open until the offline physical probe supplies
render/capture/error evidence. This plan's publication step delivers a latency
candidate and that probe; it does not certify an echo-cancellation correction.

## Physical acoustic follow-up

- [x] Analyze both quiet recordings after the owner's silence/audibility
  confirmation. Replay raw/render through native APM without cloud/hardware.
- [x] Reject an unsupported fixed-delay or gain-off correction: stream-delay
  changes did not consistently improve cancellation; raw owner speech is missing.
- [x] Add and test an explicit conversation-level broadband recording with
  overlapping and post-playback speech prompts; preserve the default probe.
- [ ] Collect that user-operated recording and qualify a correction against
  actual echo residual, ordinary owner speech and genuine barge-in.
