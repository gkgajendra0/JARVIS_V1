"""Generic Hands intelligence (12 Dec 2026 brief): Live structured proposals,
verified execution context, dependency-aware scheduling and provider limits.

Real components are used throughout (romanizer, typed parameter models, the
Hands registry, httpx); only the Windows executors and the provider are faked.
"""

from __future__ import annotations

import asyncio
import json
import types

import httpx
import pydantic
import pytest

from jarvis.authority.types import ActionAttributes
from jarvis.capabilities.models import (
    CapabilityOutcomeUnknown,
    CapabilityResult,
    CapabilityStatus,
)
from jarvis.hands.provider_limits import (
    ProviderCooldown,
    ProviderRateLimited,
    _seconds_until_pacific_midnight,
    parse_rate_limit,
)
from jarvis.hands.registry import HandsCapabilityRegistry
from jarvis.voice.execution_context import ExecutedAction, ExecutionContext, is_pronoun
from jarvis.voice.hands_fast_path import LIVE_PROPOSABLE_OPERATIONS
from jarvis.voice.hands_proposals import admit, parse_proposals, request_clauses
from jarvis.voice.hands_scheduler import PlanStep, is_read_only, run_plan, schedule

PROPOSABLE = LIVE_PROPOSABLE_OPERATIONS


def _domain(op: str) -> str:
    return HandsCapabilityRegistry.default().operation(op).domain.value


def _single(op, params, evidence, reference="none"):
    parsed = parse_proposals(
        operation_hint=op,
        parameters_json=json.dumps(params),
        evidence=evidence,
        reference=reference,
        actions_json="",
    )
    assert isinstance(parsed, list), parsed
    return parsed


# --------------------------------------------------------------------------
# Proposal admission
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("transcript", "op", "params", "evidence", "reference"),
    [
        # The three follow-ups that failed on Windows only because the planner was 429.
        (
            "अच्छा, अभी 30% कर दो।",
            "set_master_volume",
            {"percent": 30},
            "अभी 30% कर दो",
            "previous_action",
        ),
        (
            "Okay. Phir se usko 40% kar do.",
            "set_master_volume",
            {"percent": 40},
            "Phir se usko 40% kar do",
            "previous_action",
        ),
        ("बंद कर दो।", "close_app", {"app": "it"}, "बंद कर दो", "previous_target"),
        (
            "Set volume to 50%.",
            "set_master_volume",
            {"percent": 50},
            "Set volume to 50%",
            "none",
        ),
        ("Notepad kholo", "open_app", {"app": "Notepad"}, "Notepad kholo", "none"),
        # Devanagari transcript, Latin evidence (script-insensitive quote check).
        ("नोटपैड बंद करो", "close_app", {"app": "Notepad"}, "नोटपैड बंद करो", "none"),
        (
            "Notepad band karo",
            "close_app",
            {"app": "Notepad"},
            "notepad band karo",
            "none",
        ),
    ],
)
def test_live_proposal_admitted_for_quoted_request(
    transcript, op, params, evidence, reference
):
    admission = admit(
        _single(op, params, evidence, reference), transcript, proposable=PROPOSABLE
    )
    assert admission.ok, admission.reason


@pytest.mark.parametrize(
    ("transcript", "op", "params", "evidence", "why"),
    [
        ("Okay. Andhra Bank", "close_app", {"app": "it"}, "band kar do", "not a quote"),
        (
            "Don't close Notepad",
            "close_app",
            {"app": "Notepad"},
            "close Notepad",
            "negation",
        ),
        ("Mute and open Notepad", "mute_master_volume", {}, "Mute", "uncovered clause"),
        ("Open Notepad", "run_shell_command", {}, "Open Notepad", "not proposable"),
    ],
)
def test_live_proposal_rejected(transcript, op, params, evidence, why):
    # 13 Dec multi-step batch: the quote is no longer an admission requirement;
    # a proposal is executable only if admission AND corroboration of its clause
    # by the deterministic grammar both succeed. The decision moved, not changed.
    from jarvis.voice.hands_proposals import corroborate

    if op not in PROPOSABLE and why != "not proposable":
        pytest.skip(f"{op} not proposable in this build")
    admission = admit(_single(op, params, evidence), transcript, proposable=PROPOSABLE)
    executable = admission.ok and all(
        corroborate(p.operation, p.parameters, clause)
        for p, clause in zip(admission.admitted, admission.clauses, strict=True)
    )
    assert not executable, why


def test_value_only_quote_is_judged_by_clause_corroboration():
    # 13 Dec stability release: the "evidence names an action word" heuristic was
    # replaced by corroboration of the whole bound clause by the deterministic
    # grammar (finding A), so the decision moved from admit() to corroborate().
    from jarvis.voice.hands_proposals import corroborate

    proposal = _single("set_master_volume", {"percent": 50}, "50%")
    admission = admit(proposal, "Set volume to 50%", proposable=PROPOSABLE)
    assert admission.ok
    clause = admission.clauses[0]
    assert corroborate("set_master_volume", {"percent": 50}, clause)
    assert not corroborate("set_master_volume", {"percent": 70}, clause)
    assert not corroborate("set_display_brightness", {"percent": 50}, clause)


def test_cross_script_loanword_quote_fails_closed_to_planner():
    # A Devanagari app name ("नोटपैड") does not equal the Latin proposal value, so
    # the Live proposal is not corroborated and falls back: safe, slower. (The
    # whole utterance is still handled by the deterministic canonical path.)
    # 13 Dec multi-step batch: judged by corroboration instead of the quote.
    from jarvis.voice.hands_proposals import corroborate

    admission = admit(
        _single("close_app", {"app": "Notepad"}, "notepad band karo"),
        "नोटपैड बंद करो",
        proposable=PROPOSABLE,
    )
    assert not (
        admission.ok
        and corroborate("close_app", {"app": "Notepad"}, admission.clauses[0])
    )


def test_multi_action_proposal_must_cover_every_clause_in_order():
    actions = [
        {"operation": "mute_master_volume", "parameters": {}, "evidence": "mute"},
        {
            "operation": "open_app",
            "parameters": {"app": "Notepad"},
            "evidence": "open Notepad",
        },
    ]
    parsed = parse_proposals(
        operation_hint="planner",
        parameters_json="{}",
        evidence="",
        reference="none",
        actions_json=json.dumps(actions),
    )
    assert isinstance(parsed, list)
    assert "mute_master_volume" in PROPOSABLE
    assert admit(parsed, "Mute and open Notepad", proposable=PROPOSABLE).ok
    # Two actions for one clause (duplicate/hallucinated step) is refused.
    dup = [actions[1], actions[1]]
    parsed_dup = parse_proposals(
        operation_hint="planner",
        parameters_json="{}",
        evidence="",
        reference="none",
        actions_json=json.dumps(dup),
    )
    assert not admit(parsed_dup, "Open Notepad", proposable=PROPOSABLE).ok


@pytest.mark.parametrize(
    ("actions_json", "parameters_json", "reference"),
    [
        ("not json", "{}", "none"),
        ("[]", "[1]", "none"),
        (json.dumps([{"operation": "x"}] * 5), "{}", "none"),
        (json.dumps([{"operation": "x", "parameters": "{"}]), "{}", "none"),
        ("", "{}", "everything"),
        ("", "{bad", "none"),
    ],
)
def test_malformed_proposals_are_rejected_before_execution(
    actions_json, parameters_json, reference
):
    parsed = parse_proposals(
        operation_hint="set_master_volume",
        parameters_json=parameters_json,
        evidence="x",
        reference=reference,
        actions_json=actions_json,
    )
    assert isinstance(parsed, str)


def test_request_clauses_drop_filler_and_split_conjunctions():
    assert len(request_clauses("Okay. Phir se usko 40% kar do.")) == 1
    assert len(request_clauses("Mute and open Notepad")) == 2


# --------------------------------------------------------------------------
# Verified execution context
# --------------------------------------------------------------------------


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def _ctx():
    clock = Clock()
    return ExecutionContext(clock=clock), clock


def _record(
    ctx, generation, op, params, *, ok=True, verified=True, identity=None, text="t"
):
    ctx.record(
        generation=generation,
        source_text=text,
        actions=[ExecutedAction(op, params, ok, verified, identity or {})],
        domain_of=_domain,
    )


def test_previous_action_modification_keeps_operation_and_changes_value():
    ctx, _ = _ctx()
    _record(ctx, 1, "set_master_volume", {"percent": 50}, text="volume 50% kar do")
    res = ctx.resolve(
        generation=2,
        operation="set_master_volume",
        parameters={"percent": 30},
        reference="previous_action",
        domain_of=_domain,
    )
    assert res.kind == "resolved"
    assert res.parameters == {"percent": 30}


def test_close_it_resolves_to_single_open_app_with_verified_identity():
    ctx, _ = _ctx()
    _record(
        ctx,
        1,
        "open_app",
        {"app": "Notepad"},
        identity={"app_id": "notepad.exe"},
        text="Notepad kholo",
    )
    res = ctx.resolve(
        generation=2,
        operation="close_app",
        parameters={"app": "usko"},
        reference="previous_target",
        domain_of=_domain,
    )
    assert res.kind == "resolved"
    assert res.parameters["app"] == "Notepad"
    assert res.identity == {"app_id": "notepad.exe"}
    # 13 Dec (finding B): only the verified target identity is carried forward,
    # never the earlier utterance with its obsolete values.
    assert res.grounding_text == "Notepad"


def test_open_it_again_after_close():
    ctx, _ = _ctx()
    _record(ctx, 1, "open_app", {"app": "Calculator"})
    _record(ctx, 2, "close_app", {"app": "Calculator"})
    res = ctx.resolve(
        generation=3,
        operation="open_app",
        parameters={"app": "it"},
        reference="previous_target",
        domain_of=_domain,
    )
    assert res.kind == "resolved" and res.parameters["app"] == "Calculator"
    # ...but "close it" again is not applicable (already closed): ask.
    res2 = ctx.resolve(
        generation=3,
        operation="close_app",
        parameters={"app": "it"},
        reference="previous_target",
        domain_of=_domain,
    )
    assert res2.kind == "clarify"


def test_multiple_plausible_targets_ask_instead_of_choosing_by_recency():
    ctx, _ = _ctx()
    _record(ctx, 1, "open_app", {"app": "Notepad"})
    _record(ctx, 2, "open_app", {"app": "Calculator"})
    res = ctx.resolve(
        generation=3,
        operation="close_app",
        # 13 Dec (finding B): an explicitly named target now always wins over
        # context, so the referring form is a pronoun (was the verb "बंद").
        parameters={"app": "it"},
        reference="previous_target",
        domain_of=_domain,
    )
    assert res.kind == "clarify"
    assert "Calculator" in res.question and "Notepad" in res.question


def test_failed_unverified_and_stale_actions_are_never_context():
    ctx, clock = _ctx()
    _record(ctx, 1, "open_app", {"app": "Paint"}, ok=False)
    _record(ctx, 1, "open_app", {"app": "Word"}, verified=False)
    assert ctx.entries == ()
    _record(ctx, 1, "open_app", {"app": "Notepad"})
    clock.now += 601
    res = ctx.resolve(
        generation=2,
        operation="close_app",
        parameters={"app": "it"},
        reference="previous_target",
        domain_of=_domain,
    )
    assert res.kind == "clarify"
    # Too many utterances ago is also stale.
    ctx2, _ = _ctx()
    _record(ctx2, 1, "open_app", {"app": "Notepad"})
    res = ctx2.resolve(
        generation=9,
        operation="close_app",
        parameters={"app": "it"},
        reference="previous_target",
        domain_of=_domain,
    )
    assert res.kind == "clarify"


def test_previous_action_does_not_transfer_to_unrelated_capability():
    ctx, _ = _ctx()
    _record(ctx, 1, "set_master_volume", {"percent": 50})
    res = ctx.resolve(
        generation=2,
        operation="close_app",
        parameters={"app": "it"},
        reference="previous_action",
        domain_of=_domain,
    )
    assert res.kind in {"unsupported", "clarify"}


def test_pronoun_with_no_context_asks():
    ctx, _ = _ctx()
    res = ctx.resolve(
        generation=1,
        operation="close_app",
        parameters={"app": "it"},
        reference="none",
        domain_of=_domain,
    )
    assert res.kind == "clarify"


def test_pronouns_cover_english_hinglish_devanagari():
    for word in ("it", "usko", "isko", "उसे", "इसे", "that"):
        assert is_pronoun(word), word
    assert not is_pronoun("Notepad")


def test_context_works_for_other_entity_kinds_without_new_grammar():
    # Any operation whose typed contract has an entity field participates.
    reg = HandsCapabilityRegistry.default()
    from jarvis.voice.execution_context import entity_field

    fields = {entity_field(op.operation) for op in reg.operations}
    assert "app" in fields
    assert fields & {"path", "repo", "display"}


# --------------------------------------------------------------------------
# Dependency-aware scheduling
# --------------------------------------------------------------------------


def _ok(op):
    return CapabilityResult(
        status=CapabilityStatus.SUCCEEDED,
        capability_key="k",
        operation=op,
        data={"verification_passed": True},
    )


def test_read_only_requires_executor_profile():
    assert is_read_only(ActionAttributes())
    assert not is_read_only(None)
    assert not is_read_only(ActionAttributes(reversible_local_change=True))


def test_schedule_batches_distinct_domain_reads_and_serialises_mutations():
    steps = [
        PlanStep(0, "get_master_volume", {}, "audio", True),
        PlanStep(1, "get_display_brightness", {}, "display", True),
        PlanStep(2, "open_app", {"app": "Notepad"}, "apps", False),
        PlanStep(3, "close_app", {"app": "Calculator"}, "apps", False),
        PlanStep(4, "get_master_volume", {}, "audio", True),
        PlanStep(5, "list_windows", {}, "audio", True),
    ]
    assert schedule(steps) == [[0, 1], [2], [3], [4], [5]]


@pytest.mark.asyncio
async def test_run_plan_stops_at_failure_and_reports_partial_truth():
    calls = []

    def execute(*, session_id, operation, parameters, origin):
        calls.append(operation)
        if operation == "close_app":
            return CapabilityResult(
                status=CapabilityStatus.FAILED,
                capability_key="k",
                operation=operation,
                data={},
                reason="not running",
            )
        return _ok(operation)

    steps = [
        PlanStep(0, "mute_master_volume", {}, "audio", False),
        PlanStep(1, "close_app", {"app": "X"}, "apps", False),
        PlanStep(2, "open_app", {"app": "Y"}, "apps", False),
    ]
    outcome = await run_plan(
        steps,
        execute=execute,
        session_id="s",
        is_current=lambda: True,
        verified=lambda r: r.data.get("verification_passed", r.ok),
    )
    assert calls == ["mute_master_volume", "close_app"]
    assert [s.status for s in outcome.steps] == ["succeeded", "failed", "not_started"]
    assert not outcome.ok


@pytest.mark.asyncio
async def test_run_plan_never_continues_or_retries_after_unknown_outcome():
    calls = []

    def execute(*, session_id, operation, parameters, origin):
        calls.append(operation)
        raise CapabilityOutcomeUnknown(
            CapabilityResult(
                status=CapabilityStatus.FAILED,
                capability_key="k",
                operation=operation,
                data={},
                reason="lost",
            )
        )

    steps = [
        PlanStep(0, "open_app", {"app": "A"}, "apps", False),
        PlanStep(1, "mute_master_volume", {}, "audio", False),
    ]
    outcome = await run_plan(
        steps,
        execute=execute,
        session_id="s",
        is_current=lambda: True,
        verified=lambda r: True,
    )
    assert calls == ["open_app"]
    assert outcome.steps[0].status == "outcome_unknown"
    assert outcome.steps[1].status == "not_started"


@pytest.mark.asyncio
async def test_run_plan_stops_when_superseded_between_batches():
    current = {"value": True}

    def execute(*, session_id, operation, parameters, origin):
        current["value"] = False  # a newer request arrives during step 0
        return _ok(operation)

    steps = [
        PlanStep(0, "mute_master_volume", {}, "audio", False),
        PlanStep(1, "open_app", {"app": "B"}, "apps", False),
    ]
    outcome = await run_plan(
        steps,
        execute=execute,
        session_id="s",
        is_current=lambda: current["value"],
        verified=lambda r: True,
    )
    assert outcome.steps[0].status == "succeeded"
    assert outcome.steps[1].status == "not_started"


@pytest.mark.asyncio
async def test_concurrent_reads_actually_overlap_without_blocking_the_loop():
    import threading
    import time

    active, peak, lock = [0], [0], threading.Lock()

    def execute(*, session_id, operation, parameters, origin):
        with lock:
            active[0] += 1
            peak[0] = max(peak[0], active[0])
        time.sleep(0.05)
        with lock:
            active[0] -= 1
        return _ok(operation)

    ticks = 0

    async def ticker():
        nonlocal ticks
        for _ in range(10):
            await asyncio.sleep(0.005)
            ticks += 1

    steps = [
        PlanStep(0, "get_master_volume", {}, "audio", True),
        PlanStep(1, "get_display_brightness", {}, "display", True),
    ]
    await asyncio.gather(
        run_plan(
            steps,
            execute=execute,
            session_id="s",
            is_current=lambda: True,
            verified=lambda r: True,
        ),
        ticker(),
    )
    assert peak[0] == 2
    assert ticks == 10


# --------------------------------------------------------------------------
# Provider reliability
# --------------------------------------------------------------------------


class _RateLimit(Exception):
    status_code = 429

    def __init__(self, body=None, headers=None):
        super().__init__("429")
        self.body = body
        self.response = types.SimpleNamespace(headers=headers or {})


def test_parse_rate_limit_reads_quota_failure_and_retry_info():
    body = {
        "error": {
            "code": 429,
            "details": [
                {
                    "@type": "type.googleapis.com/google.rpc.QuotaFailure",
                    "violations": [
                        {
                            "quotaId": "GenerateRequestsPerDayPerProjectPerModel-FreeTier",
                            "quotaMetric": "generativelanguage.googleapis.com/generate_content_free_tier_requests",
                            "quotaValue": "250",
                        }
                    ],
                },
                {
                    "@type": "type.googleapis.com/google.rpc.RetryInfo",
                    "retryDelay": "21s",
                },
            ],
        }
    }
    info = parse_rate_limit(RuntimeError("wrapped").with_traceback(None))
    assert info is None
    wrapped = RuntimeError("planner failed")
    wrapped.__cause__ = _RateLimit(body)
    info = parse_rate_limit(wrapped)
    assert info is not None
    assert info.scope == "per_day"
    assert info.quota_values == ("250",)
    assert info.retry_after_s == 21.0


def test_parse_rate_limit_falls_back_to_retry_after_header():
    info = parse_rate_limit(_RateLimit(body=None, headers={"retry-after": "7"}))
    assert info.retry_after_s == 7.0 and info.scope == "unknown"


def test_cooldown_uses_evidence_not_assumptions():
    clock = Clock()
    cooldown = ProviderCooldown(clock=clock)
    assert cooldown.remaining_s() == 0
    wait = cooldown.note_rate_limit(
        parse_rate_limit(_RateLimit(headers={"retry-after": "12"}))
    )
    assert wait == 12
    assert cooldown.remaining_s() == 12
    clock.now += 12.5
    assert cooldown.remaining_s() == 0
    # Unknown scope, no Retry-After: short bounded default, not "daily quota".
    wait = cooldown.note_rate_limit(parse_rate_limit(_RateLimit()))
    assert 1 <= wait <= 60
    cooldown.note_success()
    assert cooldown.remaining_s() == 0


def test_pacific_midnight_is_bounded():
    assert 0 < _seconds_until_pacific_midnight() <= 24 * 3600


class _Model(pydantic.BaseModel):
    value: int = 0


class _FakeInteractions:
    def __init__(self, error=None) -> None:
        self.calls = 0
        self.error = error

    async def create(self, **_kwargs):
        self.calls += 1
        raise self.error


def _gemini_client(interactions):
    from jarvis.hands.provider_adapters import GeminiStructuredOutputClient

    client = types.SimpleNamespace(aio=types.SimpleNamespace(interactions=interactions))
    return GeminiStructuredOutputClient(client=client, model="gemini-test")


@pytest.mark.asyncio
async def test_429_sets_cooldown_and_next_request_is_not_sent():
    from jarvis.hands.planner import classify_provider_failure
    from jarvis.hands.provider_limits import GEMINI_PLANNER_COOLDOWN

    interactions = _FakeInteractions(_RateLimit(headers={"retry-after": "30"}))
    gemini = _gemini_client(interactions)
    GEMINI_PLANNER_COOLDOWN.note_success()
    try:
        with pytest.raises(ProviderRateLimited) as first:
            await gemini.parse_with_telemetry(
                system_prompt="s", input_payload={}, response_model=_Model
            )
        assert first.value.sent is True
        assert interactions.calls == 1
        assert classify_provider_failure(first.value) == "rate_limited"
        with pytest.raises(ProviderRateLimited) as second:
            await gemini.parse_with_telemetry(
                system_prompt="s", input_payload={}, response_model=_Model
            )
        assert second.value.sent is False
        assert interactions.calls == 1  # withheld: no request, no quota use
        assert 0 < second.value.retry_after_s <= 30
    finally:
        GEMINI_PLANNER_COOLDOWN.note_success()


def test_pooled_planner_client_has_explicit_timeouts_not_httpx_default():
    from pathlib import Path

    from jarvis.hands import provider_adapters

    source = Path(provider_adapters.__file__).read_text(encoding="utf-8")
    assert "httpx.Timeout(" in source
    assert (
        httpx.AsyncClient().timeout.read == 5.0
    )  # the default that caused 5 s failures


# --------------------------------------------------------------------------
# End to end: real governed path (orchestrator, resolver, executors), with a
# planner that must not be called (or is rate limited).
# --------------------------------------------------------------------------

from tests.test_windows_practical_commands import (
    APPS,  # noqa: F401
    FakeAudio,
    FakeCatalog,
    FakeLifecycle,
    ForbiddenPlanner,
    RecordingAuthority,
)


@pytest.fixture
def live(monkeypatch):
    from jarvis.capabilities.discovery import CapabilityResolver
    from jarvis.capabilities.runtime import CapabilityRuntime
    from jarvis.capabilities.windows_native import (
        AppLifecycleExecutor,
        SystemAudioExecutor,
    )
    from jarvis.conversation import ConversationRole, ConversationSession
    from jarvis.voice.hands_latency_tool import LatencyOptimizedHandsGoalAgentTools

    monkeypatch.setattr(
        "jarvis.hands.orchestrator.WindowsAppsFolderCatalog", FakeCatalog
    )
    lifecycle, audio = FakeLifecycle(), FakeAudio()
    app_executor = AppLifecycleExecutor(lifecycle, catalog=FakeCatalog())
    audio_executor = SystemAudioExecutor(audio)
    authority, planner = RecordingAuthority(), ForbiddenPlanner()
    runtime = CapabilityRuntime(
        executors=(app_executor, audio_executor),
        resolver=CapabilityResolver(
            (), builtins=(app_executor.descriptor, audio_executor.descriptor)
        ),
        authority=authority,
        hands_planner=planner,
    )
    conversation = ConversationSession(session_id="live")
    conversation.start()
    tools = LatencyOptimizedHandsGoalAgentTools(runtime, conversation)

    class W:
        pass

    w = W()
    w.lifecycle, w.audio, w.authority, w.planner, w.tools = (
        lifecycle,
        audio,
        authority,
        planner,
        tools,
    )

    async def say(
        text, hint="", params="{}", evidence="", reference="none", actions=""
    ):
        conversation.begin_user_activity()
        conversation.accept_turn(ConversationRole.USER, text)
        return await tools.execute_goal(
            operation_hint=hint,
            parameters_json=params,
            evidence=evidence,
            reference=reference,
            actions_json=actions,
        )

    w.say = say
    return w


@pytest.mark.asyncio
async def test_e2e_devanagari_follow_up_volume_runs_without_planner(live):
    await live.say("Set volume to 50%.")
    result = await live.say(
        "अच्छा, अभी 30% कर दो।",
        hint="set_master_volume",
        params=json.dumps({"percent": 30}),
        evidence="अभी 30% कर दो",
        reference="previous_action",
    )
    assert result["ok"] is True, result
    assert live.audio.calls[-1] == ("set_volume", 30.0)
    assert live.planner.calls == 0


@pytest.mark.asyncio
async def test_e2e_hinglish_repeat_with_new_value(live):
    await live.say("Set volume to 50%.")
    result = await live.say(
        "Okay. Phir se usko 40% kar do.",
        hint="set_master_volume",
        params=json.dumps({"percent": 40}),
        evidence="Phir se usko 40% kar do",
        reference="previous_action",
    )
    assert result["ok"] is True, result
    assert live.audio.calls[-1] == ("set_volume", 40.0)
    assert live.planner.calls == 0


@pytest.mark.asyncio
async def test_e2e_devanagari_close_it_uses_verified_target(live):
    await live.say("Notepad kholo")
    result = await live.say(
        "बंद कर दो।",
        hint="close_app",
        params=json.dumps({"app": "it"}),
        evidence="बंद कर दो",
        reference="previous_target",
    )
    assert result["ok"] is True, result
    assert live.lifecycle.calls[-1] == ("close", "Notepad")
    assert live.planner.calls == 0


@pytest.mark.asyncio
async def test_e2e_wrong_value_in_proposal_is_not_executed(live):
    # The model proposes 70 but the user said 30: grounding refuses the value.
    await live.say("Set volume to 50%.")
    result = await live.say(
        "अच्छा, अभी 30% कर दो।",
        hint="set_master_volume",
        params=json.dumps({"percent": 70}),
        evidence="अभी 30% कर दो",
        reference="previous_action",
    )
    assert ("set_volume", 70.0) not in live.audio.calls
    assert result["ok"] is False or live.audio.calls[-1] == ("set_volume", 30.0)


@pytest.mark.asyncio
async def test_e2e_ambiguous_close_asks_and_executes_nothing(live):
    await live.say("open Calculator")
    await live.say("open Paint")
    before = list(live.lifecycle.calls)
    result = await live.say(
        "बंद कर दो।",
        hint="close_app",
        params=json.dumps({"app": "it"}),
        evidence="बंद कर दो",
        reference="previous_target",
    )
    assert result["status"] == "clarification_required"
    assert result["execution_outcome"] == "not_started"
    assert live.lifecycle.calls == before
    assert live.planner.calls == 0


@pytest.mark.asyncio
async def test_e2e_multi_action_runs_in_order_with_one_authorization_each(live):
    result = await live.say(
        "Mute and open Notepad",
        hint="planner",
        actions=json.dumps(
            [
                {
                    "operation": "mute_master_volume",
                    "parameters": {},
                    "evidence": "Mute",
                },
                {
                    "operation": "open_app",
                    "parameters": {"app": "Notepad"},
                    "evidence": "open Notepad",
                },
            ]
        ),
    )
    assert result["ok"] is True, result
    assert result["completion_mode"] == "live_plan"
    assert [s["status"] for s in result["step_outcomes"]] == ["succeeded", "succeeded"]
    assert live.audio.calls == [("set_mute", True)]
    assert live.lifecycle.calls == [("open", "Notepad")]
    assert live.authority.events.count("consume") == 2
    assert live.planner.calls == 0


@pytest.mark.asyncio
async def test_e2e_multi_action_with_ungrounded_step_runs_nothing(live):
    # Spotify is not installed: the whole plan falls back BEFORE any step runs.
    result = await live.say(
        "Mute and open Spotify",
        hint="planner",
        actions=json.dumps(
            [
                {
                    "operation": "mute_master_volume",
                    "parameters": {},
                    "evidence": "Mute",
                },
                {
                    "operation": "open_app",
                    "parameters": {"app": "Spotify"},
                    "evidence": "open Spotify",
                },
            ]
        ),
    )
    assert live.audio.calls == []
    assert live.lifecycle.calls == []
    assert result["ok"] is False


@pytest.mark.asyncio
async def test_e2e_unquoted_lifecycle_like_proposal_falls_back(live):
    result = await live.say(
        "Okay. Andhra Bank",
        hint="close_app",
        params=json.dumps({"app": "it"}),
        evidence="band kar do",
        reference="previous_target",
    )
    assert live.lifecycle.calls == []
    assert result["ok"] is False


@pytest.mark.asyncio
async def test_e2e_previous_authorization_is_not_reused(live):
    await live.say("open Calculator")
    await live.say(
        "Close it",
        hint="close_app",
        params=json.dumps({"app": "it"}),
        evidence="Close it",
        reference="previous_target",
    )
    # Each executed operation got its own authorize + consume.
    assert live.authority.events.count("authorize:open_app") == 1
    assert live.authority.events.count("authorize:close_app") == 1
    assert live.authority.events.count("consume") == 2


# --------------------------------------------------------------------------
# Local ASR candidate harness
# --------------------------------------------------------------------------


def test_whisper_spec_accepts_windows_drive_paths():
    from jarvis.asr.engines import _whisper_spec

    assert _whisper_spec(r"E:\Models\fw-small:cuda:float16") == (
        r"E:\Models\fw-small",
        "cuda",
        "float16",
    )
    assert _whisper_spec("small") == ("small", "cpu", "")
    assert _whisper_spec(r"E:\Models\fw") == (r"E:\Models\fw", "cpu", "")


def test_cmd_engine_runs_external_recogniser_per_utterance(tmp_path):
    import sys

    import numpy as np

    from jarvis.asr.engines import build_engine

    script = tmp_path / "rec.py"
    script.write_text(
        "import sys, wave\n"
        "w = wave.open(sys.argv[1]); print('frames', w.getnframes() > 0, w.getframerate())\n",
        encoding="utf-8",
    )
    engine = build_engine(f'cmd:"{sys.executable}" "{script}" {{wav}}')
    rate = 16_000
    tone = (np.sin(np.arange(rate) * 2 * np.pi * 220 / rate) * 8000).astype(np.int16)
    silence = np.zeros(rate, dtype=np.int16)
    hyps = (
        engine.accept(np.concatenate([silence, tone, silence, silence]))
        + engine.flush()
    )
    assert hyps and hyps[0].text == "frames True 16000"
    with pytest.raises(ValueError):
        build_engine("cmd:recognise")
