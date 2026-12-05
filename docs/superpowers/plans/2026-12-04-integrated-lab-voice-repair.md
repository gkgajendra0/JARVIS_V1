# Integrated lab voice repair implementation plan

> **For agentic workers:** Use superpowers:executing-plans, test-driven development and one independent integrated review.

**Goal:** Implement the owner's approved consolidated repair following the failed 95170dab acceptance, without claiming physical acceptance.

**Architecture:** Opt in through the existing restricted ParallelInput lab. Keep the canonical conversation turn as the operation authority, bind its native input identity to a bounded frozen request-audio snapshot, and share that snapshot with independent transcription. Retain exact transcript agreement, speaker and consent gates. Reuse the existing callback-owned LocalAudioOutput in this lab to own cancellation/pause and continuous AEC reference, rather than modifying stock player internals. Add bounded sealed acoustic recording only under a separate explicit flag.

**Tech stack:** Python, google-genai 2.22.0, livekit-agents/google 1.8.3, livekit 1.1.18, existing local Silero and Windows DPAPI.

**Spec:** Owner-approved six-area investigation/repair plan and eight implementation requirements in this chat, 4 December 2026. This document records implementation choices within that approval; no new approval or provider work is inferred.

## Global constraints

- Lab-only explicit opt-in; baseline, read-only labs and normal production retain their behavior.
- No provider requests, Paid fallback, provider migration, production installation/activation or merge.
- Preserve exact transcript agreement, identity thresholds, Hello and operation consent.
- Preserve all retained labs; no pruning or rewriting their evidence.
- Commit/push one reviewed candidate to claude/slice1-review-20261127.

## Review focus

- Late noise and another speaker must never replace a finalized request's PCM.
- Native generation starts are not independent proof of human interruption.
- Cancellation during backpressure must never forward a stale frame afterward.
- API rejection diagnostics must not contain audio, transcript or credentials.
- Lost audio continuity or identity must fail closed, rather than borrow another request.

## Coordinated implementation

- [ ] Add failing regressions for frozen audio, input-ID settlement, shared transcription PCM, native synthetic interruption, API transport/error details, output cancellation/pause and bounded acoustic evidence.
- [ ] Implement request audio boundaries/identity and connect native input IDs to canonical acceptance. Preserve existing non-opt-in behavior.
- [ ] Implement documented transcription requests using the pinned real SDK transport offline; validate WAV and audit sanitized rejection fields. Do not assert the API failure is solved without live qualification.
- [ ] Integrate synthetic-generation interruption filtering and deterministic preparation/reuse; never suppress genuine server interruption or weaken private output gates.
- [ ] Reuse callback-owned output only in the opt-in lab; bound buffering, cancel stale writers, maintain continuous reverse-reference processing and sample-based completion.
- [ ] Add separate opt-in aligned raw/processed/render evidence with bounded rolling retention, sealed request snapshots and identity metadata, without changing AEC settings.
- [ ] Run focused regressions, pinned dependency characterization and complete offline pytest/lint; independently review the integrated diff and resolve material findings.
- [ ] Document confirmed corrections, limits, and one pinned-candidate acceptance procedure; commit and push, report CI link without polling.

## Validation record

Pending. Offline success must remain separate from API, hardware and conversational acceptance.


## Independent review follow-up

The checkpoint 3759c3cb is preserved. Follow-up changes fail closed on missing input IDs, generation-only request creation, ambiguous unbound multi-segment speech and detectable lost request boundaries. This is deliberately conservative: a legitimate paused question may be rejected until all constituent speech segments can be independently associated and verified. No full ADC continuity proof is claimed. The new sink discards forward resampler history on cancellation while keeping reverse reference continuous. Optional acoustic capture is enabled only by the first forwarded conversation frame and detached at wake close, with no standby/shutdown snapshot. Callback capture pairs and snapshots are synchronized without holding the diagnostic lock across native DSP.

The API acceptance, physical echo trigger, genuine barge-in, playback hardware tail and complete multi-segment ownership remain unqualified. The native server interruption path has not been disabled. Offline test execution and hosted CI are not attested by this document. Do not activate production or enable Paid fallback.


## Coordinated request lifecycle follow-up

Reviewed the actual LiveKit Google adapter at tag `livekit-agents@1.8.3` and Gemini Live documentation. The adapter creates a generation and synthetic input-speech-start before receiving input text; generation completion emits a final transcript synchronously, while server interruption can really cancel generation. The restricted lab now waits for input words before binding an acoustic request, refuses changed activity or application-generated replies, and retires provider completion by exact input ID. Local VAD segments before that binding may form one bounded request; the full PCM must agree with native pending text before a multi-segment request can be accepted, and every constituent segment must pass the existing quality and owner score policy (minimum score, never average). A rejected native final closes the protected wake, with no replay. Clarification and legitimate not-saved outcomes retain the existing memory response path. No production default, biometric threshold, AEC setting, provider model, or paid routing policy was changed.

Sources: https://github.com/livekit/agents/blob/livekit-agents%401.8.3/livekit-plugins/livekit-plugins-google/livekit/plugins/google/realtime/realtime_api.py ; https://ai.google.dev/gemini-api/docs/live-guide

Limits: independent consensus may be unavailable or late; multi-segment input then fails closed. Short segments still use the existing quality threshold. The SDK exposes no reliable sample-index identity for automatic provider VAD, so temporal association and physical echo rejection remain qualification items. No offline suite or physical acceptance is attested by this commit. Do not deploy to production until both pass.

All grouped verification clips must exactly partition the transcription PCM, including gaps; a changed prefix is rejected. The project and personal output wrappers now consult the same opt-in physical cancellation token across asynchronous context/lease checks. This prevents already pending frames from crossing a hardware-buffer clear. Non-lab sinks return no token and keep the existing behavior.

The native final/local VAD end ordering is now explicitly coordinated: one exact bound final may wait within the existing 2.5-second follow-up grace; it cannot authorize until the acoustic snapshot closes, and duplicate/late events cannot borrow another request. The real SDK integration regression connects native generation, consensus, frozen request PCM, aggregated speaker evidence, canonical settlement and private audio/caption release. Biometrics and network are simulated in that test, not certified. New wrappers use a dependency-free optional output-boundary helper so normal sinks do not import lab hardware code.
