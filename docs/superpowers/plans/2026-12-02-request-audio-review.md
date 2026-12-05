# Request audio lifecycle review completion

Continue Claude's repair at `0b151744f6c6b17d3632cdbf8ae5a0a5609a4e42`
on the existing review branch. Preserve Hello, thresholds, the audio renderer,
baseline/read-only restrictions and retained labs. No merge, activation, Paid
evaluation or live provider/hardware calls.

- [x] Inspect the latest source, integrated tests and exact-head CI.
- [x] Reproduce and repair wordless-turn cleanup crossing a newer provider
  generation: the newer transcript must never consume older owner PCM.
- [x] Check bounding/eviction and queued request identity without introducing
  alternative authorization or changing speaker thresholds.
- [x] Verify the final integrated delay, speaker-switch, cleanup and memory
  isolation regressions with actual pinned dependencies; run full offline tests,
  lint and independent final review.
- [ ] Publish the consolidated correction and check CI on the exact final SHA;
  provide the one next isolated acceptance run, with live results still pending.

Verification on the final source: **5,728 passed, 20 skipped, zero failures**
in the full offline suite (662.15 s), using the existing real SDK dependencies.
Five existing warnings remain: four Google Python support warnings and the
baseline unawaited disclosure-verification coroutine warning. Ruff lint,
formatting across 1,403 files and `git diff --check` pass.

Independent review reproduced the wordless cross-speaker defect before the fix
and verified the corrected epoch, non-owner result and zero private playback.
The bound mismatch regression also failed before the correction and passed
afterward. Final independent review found no further actionable issues in this
batch. The original 22-second delay and speaker-switch cases are included in
the passing full suite; live hardware/provider acceptance remains pending.


