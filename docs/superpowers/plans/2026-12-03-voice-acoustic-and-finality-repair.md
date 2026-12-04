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
- [ ] Publish the review commit and CI link without waiting for hosted CI.

An acoustic probe that needs physical playback remains user-operated. Offline
SDK tests and local ASR are distinct from a real-device acceptance result.

The owner explicitly selected existing Free Gemini Flash-Lite parallel
transcription after both local Whisper candidates failed the Hindi qualification.
See `../specs/2026-12-04-parallel-input-and-acoustic-probe.md` for exact binding,
agreement, usage and isolation requirements. No local ASR is integrated.

The acoustic defect remains open until the offline physical probe supplies
render/capture/error evidence. This plan's publication step delivers a latency
candidate and that probe; it does not certify an echo-cancellation correction.
