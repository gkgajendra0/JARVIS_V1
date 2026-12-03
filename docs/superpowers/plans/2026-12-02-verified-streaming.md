# Verified Streaming Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox syntax for tracking.

**Goal:** Restore prompt streamed answers using the existing blocking canonical
request-preparation path, preserving privacy and consent.

**Architecture:** Owner-enforced Gemini project sessions prepare each request
through `prepare_project_turn` before a substantive answer. Tool calls finalize
canonical input in the pinned plugin; speaker verification and context delivery
precede streaming. Existing output gates remain the safety fallback.

**Tech Stack:** Existing Python, LiveKit 1.8.3 Google plugin, AgentSession and
canonical memory; no new service, model or dependency.

**Spec:** ../specs/2026-12-02-verified-voice-streaming-design.md

## Constraints and review focus

No merge, activation, Paid evaluation, live provider/hardware calls, Hello or
speaker-threshold change. Preserve lab exposure and retained evidence. Check
truncated/tailing input, same-activity supersession, another speaker mid-chain,
skipped preparation, reconnect and explicit consent refusal.

## Tasks

- [x] Add real-SDK tests in `tests/learning/test_verified_voice_streaming.py`:
  input + blocking tool finalization + verified tool result + first answer
  frame before deliberately withheld answer turn-complete; same-wake follow-up;
  denied/unknown speaker; skipped-tool fallback; partial/tail input safety.
- [x] Add per-session policy in `project_voice.py`; suppress all eager/fast
  preload entry points for the selected policy. Add exact latest-source check
  after awaited preparation, including same-activity supersession.
- [x] Wire policy and agent instructions through `runtime.py` and `agent.py`
  without changing tool ids/allowlists, baseline or system speech. Require the
  existing blocking tool before substantive answers in this mode.
- [x] Add request timing diagnostics that separate speech-end, canonical input,
  preparation, verdict and first audio; record skipped-tool repair separately.
- [x] Verify legacy fallback plus new default production-mode paths, full
  relevant/offline tests and lint; independent final privacy/lifecycle review.
- [ ] Publish the reviewed correction on the existing branch, verify exact-head
  CI, and give one fresh isolated latency/privacy acceptance run. Do not claim
  natural live timing from synthetic tests or prompt compliance alone.

## Verification recorded before publication

On 2026-12-03, the unchanged final source passed the full offline suite:
5,743 passed, 20 skipped, five warnings. Repository-wide Ruff lint and format
checks passed. The late-input fallback also passed four uninstrumented repeats;
the affected 47-test group passed with a temporary ordering trace. Independent
final review found no new confirmed authorization or lifecycle blocker.

Publication and exact-SHA CI results are recorded in the handoff after the
commit exists. Live timing, provider tool selection and complete capture are
not certified by these offline results. The fresh isolated live run remains
user-operated; prior labs and production are unchanged.
