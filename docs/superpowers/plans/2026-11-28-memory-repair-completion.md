# Memory repair completion plan

> Execute continuously in the isolated review checkout. The user requested a complete consolidated review, one correction batch, then testing; no further handoff prompts.

Goal: close reproducible defects across the three approved repairs at base `5f7020eda8e08fa0f417bb291c880222b7d64237`.

Constraints: preserve Hello, baseline/read-only lab restrictions, prior lab evidence, and unrelated behavior. No main merge, production activation, Paid evaluation, or live provider calls. Fresh live acceptance remains an owner-operated final gate.

## Consolidated scope and implementation

- [x] Request identity: keep an explicit active-chain flag separate from a missing first transcript; bind the originating speech once, including empty wake history. Block interlopers and preserve original learning exclusions. Add real ConversationSession regressions.
- [x] Deferred private release: capture request/activity before awaits and revalidate before receipt, legacy inspection, archive search, or preload releases. Test suspended dependencies with newer speech/turns and closed sessions.
- [x] Correction consistency: preserve eligible structured fact identity, clear contradicted derived metadata, and retain owned-item scope on explicit correction. Test read/correct/forget with real storage, including event/plan metadata.
- [x] Private output: use one validation path for buffered/live audio and text; refresh pending/cached verdicts on exact request AND activity change; stop on closing. Bound held data and wait for the stock provider's actual final-input event rather than assuming output EOF means input final. Clear queued private playback immediately at new user speech. Test real SDK event ordering with synthetic network only.
- [x] Run combined relevant tests and full offline suite without stubs; preserve injected Git settings in process-local verifier. Resolve introduced failures; record unrelated limitations accurately.
- [ ] Review whole final interaction, publish one correction batch on requested branch, inspect exact-head CI, and provide one fresh-lab test script/checklist. No claim of live acceptance from CI.

## Evidence and decisions

Baseline learning suite in this environment: 1962 passed, 9 skipped. Existing dependency/runtime warnings recorded in the verification logs. Offline tests use the existing Python dependencies, not an alternate SDK stub.

Direct service duplicate-label concurrency is not included as a blocker without demonstrated supported-runtime reachability. Legacy retained home_city records remain unchanged; acceptance uses fresh lab roots. Request-by-request privacy checks remain enabled only under the existing speaker-enforcement flag.

Final local verification on 2026-11-29: full offline suite **5,698 passed,
20 skipped**, with five pre-existing warnings (four Google Python-support
warnings and the baseline unawaited disclosure-verification coroutine warning).
The final integrated request/read/storage/gate/provider-order subset passed
70 tests; independent mixer/private-wake verification passed 26 tests. Ruff
lint, formatting across 1,398 files, and `git diff --check` pass.

The local verification wrapper needed a `__main__` guard for Windows spawned
workers; the initial run was stopped and repeated after correcting that
ignored wrapper. It is not a product-code change or a Paid evaluation.

Independent final review found and reproduced downstream mixer retention
(9,600 stale PCM bytes), addressed by retiring the complete playback chain;
both actual mixer queued/in-flight regressions pass. Final request/consent
integration review found no further consequential defect. Live hardware,
provider latency and owner acceptance remain to be tested in a fresh lab.

