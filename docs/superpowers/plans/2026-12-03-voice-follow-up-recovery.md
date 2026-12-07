# Voice Follow-up and Recovery Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox syntax for tracking.

**Goal:** Repair the two confirmed live failures without weakening owner verification.

**Architecture:** Adapt explicit provider transcript finality at the existing
Gemini boundary; allow an exact verified ordinary request to use already-known
context; recover from short speech only after clearing private context.

**Tech Stack:** Existing Python, Google Gen AI 2.22.0, LiveKit Google 1.8.3.

**Spec:** ../specs/2026-12-03-voice-follow-up-recovery.md

## Global Constraints

Preserve 1.5 s speaker quality and owner-score thresholds, consent, retained
labs and baseline isolation. No live calls, Paid evaluation, dependency or
provider changes, merge or activation. Personality work remains parked.

## Review Focus

Duplicate/tailing transcript after explicit final must not borrow identity.
Absent provider final must not be guessed from output completion.
Cross-project/forgotten/stale context must not use the ordinary follow-up path.
Recovery must never speak through a private model session or replay mutations.
Repeated short/noise/non-owner requests must not create a retry loop.

## Tasks

- [x] Add failing real-SDK finality tests; adapt Free Gemini creation/session
  boundary in `livekit_session.py` and a focused provider helper. Cover missing,
  duplicate, empty, finished, interim, late tool and closure events.
- [x] Add failing same-context follow-up tests in the real request harness;
  update `project_voice.py` to validate exact completed outcomes and existing
  evidence before allowing held audio. Preserve first/routing/forget guards.
- [x] Add failing short-request retry tests; implement bounded fresh-context
  recovery hooks in `runtime.py`/`canonical_active_speaker_runtime.py`. Test
  one neutral notice, closed old context, independent repeat and shutdown.
- [x] Run affected suites, full offline suite, lint/format and final independent
  code review; inspect the combined diff and update acceptance documentation.
- [ ] Commit/push to the existing review branch, report exact SHA and CI link
  without polling, and provide one fresh isolated live acceptance sequence.

## Rulings and evidence

- Ruling: keep the existing 1.5 s quality policy; unknown short speech gets a
  neutral fresh-context repeat request, not inherited identity or access.
- Real-SDK finality tests failed on the stock adapter and passed with explicit
  provider final handling; no final is invented from silence or output EOF.
- Same-context tool omission failed before the guard and passed afterward;
  cross-project and unseen archive context remain withheld.
- Review found epoch-based inheritance could admit a separate tail. Its new
  regression failed before exact-turn tracking and passed after correction.
- A deterministic test reproduced acceptance clearing a provider deadline
  before its waiting task resumed. Recheck the exact canonical source on that
  expiry edge; no timeout duration or authorization rule was loosened.
- A transport-replay regression demonstrated all canonical turns cannot be
  assumed present in a new model's bounded replay. Track current-transport
  live turns and re-establish exact delivery after a switch.
- The full retry-loop integration passed: original short input withheld,
  private context closed, one neutral notice, fresh independently verified
  longer request answered. No automatic operation replay.
