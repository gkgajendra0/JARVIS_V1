# Release 5 — coordinated voice stabilization

Status: integration work branch, not an integrated release candidate. Do not promote, merge to main, or install.

## Pinned inputs

- Release 4 candidate/base: `b17d8a0c1019b80db02e042a7edcbb2c7883c686` (PR #342).
- Experimental voice implementation/reference: `d5dad61ce51a4007181320840b7a8124c68e2ad3` (PR #338); hosted Code Quality run 47491592450 passed for that reference only.
- Owner-tested native voice baseline: `29714335695176752bdd6509a94a65ab61474650`.
- Failed integrated reference: `35322c969f1d1149356c696dd275ceb54903d2cf`.
- Original stage plan: [2026-12-05 voice baseline stabilization](https://github.com/gkgajendra0/JARVIS_V1/blob/d5dad61ce51a4007181320840b7a8124c68e2ad3/docs/superpowers/plans/2026-12-05-voice-baseline-stabilization.md).

Release 4 is not accepted or merged: D14 date wording and D15 generic-label plan retrieval are under separate read-only investigation. D3's single-Hello observation, manual grades, held-out and applicable live checks must remain accounted for. Do not fix or waive those cases in this branch. Release 4's exact-head CI and isolated schema migration/restore evidence do not qualify a later integrated head.

## Integration boundary and order

The experimental branch and Release 4 diverge (144 versus 15 commits from the common ancestor). Their ancestor-relative change lists contain 187 and 117 paths respectively; 116 overlap. Do not blindly replace Release 4 files, copy the old branch as a production release, or merge it into main.

Six inspected production overlaps have different blobs:
- `src/jarvis/voice/canonical_active_speaker_runtime.py`
- `src/jarvis/voice/memory_tools.py`
- `src/jarvis/voice/personal_context.py`
- `src/jarvis/voice/agent.py`
- `src/jarvis/memory/learning_runtime.py`
- `src/jarvis/memory/query.py`

Other inspected overlap blobs (authority/personal_learning.py, memory/service.py, memory/reply_settlement.py, voice/learning_followup.py, voice/personal_context_paging.py, voice/project_personal_session.py) match. This is a targeted inventory, not an exhaustive conflict assessment.

1. In a fresh detached or dedicated integration worktree, inventory actual tree differences, including local-only fixes. Reconcile existing voice implementation onto the pinned Release 4 base. Preserve PRs #339–#341, read authorization before duplicate membership checks, stale-request rejection, and the scoped SQL ceiling. Keep regression tests. No production settings or live data touched.
2. Preserve native voice as the reference. Keep experimental paths explicitly opt-in. Bring forward the already implemented on-demand personal lab arm and its dependencies; the lab disables project routing by design, not a production feature removal.
3. Review exact request-bound finality, owner evidence, private output gates, receipt settlement, and session retirement before accepting any public/private routing change. Unknown or mismatched speaker/input evidence must not grant private authority. No prompt-only isolation, threshold reduction or paid fallback.
4. Keep grouped-input finality, parallel input, experimental rendering, QuietWake and AcousticEvidence distinct. Do not enable them by default. QuietWake/AcousticEvidence are diagnostic comparison arms, not proven repairs. The public/private transport architecture remains unimplemented as stated in the original plan; do not claim integration complete without a reviewed design and restored project continuity.
5. Run targeted deterministic tests, then full Windows/Linux CI on the exact integrated commit. Confirm release 4 authorization and learning regression tests remain intact. Do not read or modify sealed held-out content.
6. On owner machine, use a fresh fictional seeded lab: native baseline comparison, then on-demand personal with speaker evidence and diagnostic recording; evaluate first reply, follow-up, short/noisy input, natural latency, uninterrupted long answer, deliberate barge-in, standby, denial, non-owner requests and speaker change after a private release. Run QuietWake/AcousticEvidence only as a separate approved comparison. Verify actual private tool results and audio delivery, not just transcript success.
7. Restore and qualify automatic project routing, recording and continuity in integrated mode. No unsupported claim of a working public/private router.
8. Rebase/reconcile onto the final accepted Release 4 head if it changes; repeat applicable checks and confirm rollback strategy for the final exact head. Obtain explicit owner promotion approval.

## Evidence and release gates

- [x] Pin source, base and owner-tested baseline; preserve originals.
- [x] Separate integration work branch and document required overlap reconciliation.
- [ ] Inspect local-only work and reconcile actual production/test changes.
- [ ] Exact-head offline regression and hosted CI.
- [ ] Owner-machine Free-only native voice acceptance, security and latency evidence.
- [ ] Project and personal memory integrated acceptance.
- [ ] Release 4 acceptance completed and final base reconciled.
- [ ] Explicit promotion approval.

No voice implementation has been transplanted by this planning commit. No provider call, installation, live migration, or production promotion performed. This branch is a place to do the integration, not evidence that the work is finished.
