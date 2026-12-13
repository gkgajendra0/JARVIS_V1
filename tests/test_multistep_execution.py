"""Multi-step execution (13 Dec 2026 Windows run against 72bd59b2).

Realistic Gemini Live payloads (``app_name`` aliases, model quotes with fillers,
conjunctions, paraphrases and other scripts, actions in the wrong order) through
the real voice Hands path: LatencyOptimizedHandsGoalAgentTools -> orchestrator ->
CapabilityRuntime -> real executors with fake Windows backends. The planner fails
the test if it is called unless a test says otherwise. One fixture additionally
uses the REAL authority broker with the real OPA binary (policy, approvals,
single-use permits, audit) and a test Hello verifier.
"""

from __future__ import annotations

import json
import os
import types
from pathlib import Path

import pytest
from tests.test_hands_integration_matrix import FakeDisplayBackend
from tests.test_windows_practical_commands import (
    FakeAudio,
    FakeCatalog,
    FakeLifecycle,
    ForbiddenPlanner,
    RecordingAuthority,
)

from jarvis.conversation import ConversationRole, ConversationSession


class _CountingDisplay(FakeDisplayBackend):
    def __init__(self) -> None:
        super().__init__()
        self.sets: list[int] = []
        self.reads = 0

    def get_brightness(self, display=None):
        self.reads += 1
        return super().get_brightness(display)

    def set_brightness(self, percent, display=None):
        self.sets.append(int(percent))
        return super().set_brightness(percent, display)


def _world(monkeypatch, authority, planner=None):
    from jarvis.capabilities.discovery import CapabilityResolver
    from jarvis.capabilities.runtime import CapabilityRuntime
    from jarvis.capabilities.windows_devices import DisplayControlExecutor
    from jarvis.capabilities.windows_native import (
        AppLifecycleExecutor,
        SystemAudioExecutor,
    )
    from jarvis.voice.hands_latency_tool import LatencyOptimizedHandsGoalAgentTools

    monkeypatch.setattr(
        "jarvis.hands.orchestrator.WindowsAppsFolderCatalog", FakeCatalog
    )
    lifecycle, audio, display = FakeLifecycle(), FakeAudio(), _CountingDisplay()
    executors = (
        AppLifecycleExecutor(lifecycle, catalog=FakeCatalog()),
        SystemAudioExecutor(audio),
        DisplayControlExecutor(display),
    )
    planner = planner or ForbiddenPlanner()
    runtime = CapabilityRuntime(
        executors=executors,
        resolver=CapabilityResolver(
            (), builtins=tuple(executor.descriptor for executor in executors)
        ),
        authority=authority,
        hands_planner=planner,
    )
    conversation = ConversationSession(session_id="multistep")
    conversation.start()
    tools = LatencyOptimizedHandsGoalAgentTools(runtime, conversation)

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
            actions_json=actions if isinstance(actions, str) else json.dumps(actions),
        )

    return types.SimpleNamespace(
        lifecycle=lifecycle,
        audio=audio,
        display=display,
        authority=authority,
        planner=planner,
        conversation=conversation,
        say=say,
    )


@pytest.fixture
def live(monkeypatch):
    return _world(monkeypatch, RecordingAuthority())


def act(operation, parameters=None, evidence=None, reference=None):
    item = {"operation": operation, "parameters": parameters or {}}
    if evidence is not None:
        item["evidence"] = evidence
    if reference is not None:
        item["reference"] = reference
    return item


# ------------------------------------------------- reproductions of the Windows run


@pytest.mark.asyncio
async def test_w1_mute_and_open_notepad_with_app_name_alias(live):
    # Windows: "Hands live proposal not corroborated; planner decides |
    # operation=open_app | step=1" -> 8 s planner timeout, nothing executed.
    result = await live.say(
        "Okay, now mute and open Notepad.",
        hint="planner",
        actions=[
            act("mute_master_volume", {}, "mute"),
            act("open_app", {"app_name": "Notepad"}, "open Notepad"),
        ],
    )
    assert result["ok"] is True, result
    assert live.audio.calls == [("set_mute", True)]
    assert live.lifecycle.calls == [("open", "Notepad")]
    assert live.planner.calls == 0


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "evidence",
    [
        ("Open calculator", "then close calculator"),
        ("Open calculator then close calculator",) * 2,
        (None, None),
    ],
)
async def test_w2_open_then_close_calculator_regardless_of_quotes(live, evidence):
    # Windows: "evidence does not quote the clause at the action's position".
    result = await live.say(
        "Open calculator then close calculator.",
        hint="planner",
        actions=[
            act("open_app", {"app_name": "Calculator"}, evidence[0]),
            act("close_app", {"app_name": "Calculator"}, evidence[1]),
        ],
    )
    assert result["ok"] is True, result
    assert live.lifecycle.calls == [("open", "Calculator"), ("close", "Calculator")]
    assert live.planner.calls == 0


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "evidence",
    ["Abhi 30 percent kar do", "अभी 30% कर दो", "Okay. Abhi 30% kar do.", ""],
)
async def test_w3_follow_up_value_change_without_exact_quote(live, evidence):
    # Windows: "Hands live proposal not admitted | reason=evidence is not a quote".
    await live.say("Set volume to 50%.")
    live.audio.calls.clear()
    result = await live.say(
        "Okay. Abhi 30% kar do.",
        hint="set_master_volume",
        params=json.dumps({"percent": 30}),
        evidence=evidence,
        reference="previous_action",
    )
    assert result["ok"] is True, result
    assert live.audio.calls == [("set_volume", 30.0)]
    assert live.planner.calls == 0


@pytest.mark.asyncio
async def test_w4_abhi_volume_is_handled_by_the_canonical_path(live):
    result = await live.say(
        "Okay. Abhi volume 30% kar do.",
        hint="set_master_volume",
        params=json.dumps({"percent": 30}),
        evidence="volume 30 percent",
        reference="previous_action",
    )
    assert result["ok"] is True, result
    assert live.audio.calls == [("set_volume", 30.0)]
    assert live.planner.calls == 0


@pytest.mark.asyncio
async def test_w5_devanagari_close_follow_up_with_alias(live):
    await live.say("Notepad open karo.")
    live.lifecycle.calls.clear()
    result = await live.say(
        "आप क्लोज कर दो।",
        hint="close_app",
        params=json.dumps({"app_name": "Notepad"}),
        evidence="close kar do",
        reference="previous_target",
    )
    assert result["ok"] is True, result
    assert live.lifecycle.calls == [("close", "Notepad")]
    assert live.planner.calls == 0


@pytest.mark.asyncio
async def test_w6_garbled_target_is_not_executed_without_planning(live):
    await live.say("Notepad open karo.")
    live.lifecycle.calls.clear()
    result = await live.say(
        "Check a notepad close kar do.",
        hint="close_app",
        params=json.dumps({"app_name": "Notepad"}),
        reference="previous_target",
    )
    assert live.lifecycle.calls == []
    assert result["ok"] is False


# ------------------------------------------------------- generic acceptance set


@pytest.mark.asyncio
async def test_g1_open_calculator_and_open_notepad(live):
    result = await live.say(
        "Open Calculator and open Notepad",
        hint="planner",
        actions=[
            act("open_app", {"app": "Calculator"}),
            act("open_app", {"app": "Notepad"}),
        ],
    )
    assert result["ok"] is True, result
    assert live.lifecycle.calls == [("open", "Calculator"), ("open", "Notepad")]


@pytest.mark.asyncio
async def test_g2_volume_and_brightness(live):
    result = await live.say(
        "Set volume to 30% and brightness to 50%",
        hint="planner",
        actions=[
            act("set_master_volume", {"percent": "30"}),
            act("set_display_brightness", {"percent": 50}),
        ],
    )
    assert result["ok"] is True, result
    assert live.audio.calls == [("set_volume", 30.0)]
    assert live.display.sets == [50]


@pytest.mark.asyncio
async def test_g3_close_notepad_and_open_paint(live):
    await live.say("open Notepad")
    live.lifecycle.calls.clear()
    result = await live.say(
        "Close Notepad and open Paint",
        hint="planner",
        actions=[
            act("close_app", {"app_name": "notepad"}),
            act("open_app", {"app_name": "PAINT"}),
        ],
    )
    assert result["ok"] is True, result
    assert live.lifecycle.calls == [("close", "Notepad"), ("open", "Paint")]


@pytest.mark.asyncio
async def test_g4_independent_reads_in_a_question(live):
    result = await live.say(
        "What is the volume and what is the brightness?",
        hint="planner",
        actions=[act("get_master_volume"), act("get_display_brightness")],
    )
    assert result["ok"] is True, result
    assert live.display.reads >= 1
    assert all(item.startswith("set_") is False for item, *_ in live.audio.calls)


@pytest.mark.asyncio
async def test_g5_hinglish_sequence(live):
    result = await live.say(
        "Mute karo aur Notepad kholo",
        hint="planner",
        actions=[act("mute_master_volume"), act("open_app", {"app_name": "Notepad"})],
    )
    assert result["ok"] is True, result
    assert live.audio.calls == [("set_mute", True)]
    assert live.lifecycle.calls == [("open", "Notepad")]


@pytest.mark.asyncio
async def test_g6_model_order_differs_from_spoken_order(live):
    await live.say("open Notepad")
    live.lifecycle.calls.clear()
    result = await live.say(
        "Open Calculator, then close Notepad",
        hint="planner",
        actions=[
            act("close_app", {"app_name": "Notepad"}),
            act("open_app", {"app_name": "Calculator"}),
        ],
    )
    assert result["ok"] is True, result
    assert live.lifecycle.calls == [("open", "Calculator"), ("close", "Notepad")]


# --------------------------------------------------------------- adversarial set


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("transcript", "actions"),
    [
        # wrong operation
        (
            "Mute and open Notepad",
            [act("unmute_master_volume"), act("open_app", {"app": "Notepad"})],
        ),
        # wrong target
        (
            "Open Calculator and open Notepad",
            [act("open_app", {"app": "Calculator"}), act("open_app", {"app": "Paint"})],
        ),
        # wrong value
        (
            "Set volume to 30% and open Notepad",
            [
                act("set_master_volume", {"percent": 70}),
                act("open_app", {"app": "Notepad"}),
            ],
        ),
        # missing action
        ("Mute and open Notepad", [act("open_app", {"app": "Notepad"})]),
        # duplicated action
        (
            "Mute and open Notepad",
            [act("mute_master_volume"), act("mute_master_volume")],
        ),
        # extra action
        (
            "Mute and open Notepad",
            [
                act("mute_master_volume"),
                act("open_app", {"app": "Notepad"}),
                act("open_app", {"app": "Paint"}),
            ],
        ),
        # conflicting aliases
        (
            "Mute and open Notepad",
            [
                act("mute_master_volume"),
                act("open_app", {"app": "Notepad", "app_name": "Paint"}),
            ],
        ),
        # unknown parameter name
        (
            "Mute and open Notepad",
            [act("mute_master_volume"), act("open_app", {"application": "Notepad"})],
        ),
        # negation
        (
            "Don't mute and open Notepad",
            [act("mute_master_volume"), act("open_app", {"app": "Notepad"})],
        ),
        # a question that would change things
        (
            "Should I mute and open Notepad?",
            [act("mute_master_volume"), act("open_app", {"app": "Notepad"})],
        ),
        # condition
        (
            "If it is loud, mute and open Notepad",
            [act("mute_master_volume"), act("open_app", {"app": "Notepad"})],
        ),
        # alternatives: the user wants ONE of them
        (
            "Open Notepad or open Calculator",
            [
                act("open_app", {"app": "Notepad"}),
                act("open_app", {"app": "Calculator"}),
            ],
        ),
        # temporal inversion: spoken order is not execution order
        (
            "Open Paint after close Notepad",
            [act("open_app", {"app": "Paint"}), act("close_app", {"app": "Notepad"})],
        ),
        (
            "Open Paint before close Notepad",
            [act("open_app", {"app": "Paint"}), act("close_app", {"app": "Notepad"})],
        ),
        # Hindi "baad mein" / "pehle" carry order too
        (
            "Notepad kholo, uske baad mute karo",
            [act("open_app", {"app": "Notepad"}), act("mute_master_volume")],
        ),
    ],
)
async def test_x_invalid_multi_action_requests_never_execute(live, transcript, actions):
    await live.say(transcript, hint="planner", actions=actions)
    assert live.audio.calls == []
    assert live.lifecycle.calls == []
    assert live.display.sets == []


@pytest.mark.asyncio
async def test_x_interruption_mid_plan_stops_before_the_next_side_effect(live):
    original = live.audio.set_mute

    def mute_then_new_request(muted):
        outcome = original(muted)
        live.conversation.begin_user_activity()
        return outcome

    live.audio.set_mute = mute_then_new_request
    result = await live.say(
        "Mute and open Notepad",
        hint="planner",
        actions=[act("mute_master_volume"), act("open_app", {"app_name": "Notepad"})],
    )
    assert live.lifecycle.calls == []
    assert result["status"] == "superseded"
    assert [s["status"] for s in result["step_outcomes"]] == [
        "succeeded",
        "not_started",
    ]


@pytest.mark.asyncio
async def test_x_partial_completion_is_reported_per_step(live):
    def failing_open(app):
        return {"ok": False, "launched": False, "app": app, "error": "launch refused"}

    live.lifecycle.open = failing_open
    result = await live.say(
        "Mute and open Notepad",
        hint="planner",
        actions=[act("mute_master_volume"), act("open_app", {"app_name": "Notepad"})],
    )
    assert result["ok"] is False
    statuses = [s["status"] for s in result["step_outcomes"]]
    assert statuses[0] == "succeeded"
    assert statuses[1] != "succeeded"
    assert result["completed_steps"] == 1


@pytest.mark.asyncio
async def test_x_each_action_is_authorized_and_consumed_once(live):
    await live.say(
        "Mute and open Notepad",
        hint="planner",
        actions=[act("mute_master_volume"), act("open_app", {"app_name": "Notepad"})],
    )
    assert live.authority.events.count("consume") == 2
    authorizations = [e for e in live.authority.events if e.startswith("authorize:")]
    assert authorizations == ["authorize:mute_master_volume", "authorize:open_app"]


class _RateLimitedPlanner(ForbiddenPlanner):
    async def route(self, *args, **kwargs):
        from jarvis.hands.provider_limits import ProviderRateLimited

        self.calls += 1
        raise ProviderRateLimited(30.0, sent=False)

    plan = route


@pytest.mark.asyncio
async def test_x_rejected_proposal_with_rate_limited_planner_reports_not_started(
    monkeypatch,
):
    world = _world(monkeypatch, RecordingAuthority(), planner=_RateLimitedPlanner())
    result = await world.say(
        "Mute and open Notepad",
        hint="planner",
        actions=[act("unmute_master_volume"), act("open_app", {"app": "Notepad"})],
    )
    assert world.audio.calls == [] and world.lifecycle.calls == []
    assert result["ok"] is False
    assert result.get("execution_outcome") == "not_started"
    assert "rate" in json.dumps(result).lower()


@pytest.mark.asyncio
async def test_diagnostics_name_the_failing_clause_without_user_words(
    live, monkeypatch, caplog
):
    import logging

    monkeypatch.setenv("JARVIS_HANDS_DIAGNOSTICS", "1")
    caplog.set_level(logging.INFO, logger="jarvis.voice.hands_goal_tools")
    await live.say(
        "Mute and open Notepad",
        hint="planner",
        actions=[act("mute_master_volume"), act("open_app", {"app_name": "Paint"})],
    )
    lines = [
        r.getMessage()
        for r in caplog.records
        if "proposal diagnostic" in r.getMessage()
    ]
    assert lines, caplog.text
    line = lines[-1]
    assert "stage=corroboration" in line and "category=parameter_mismatch" in line
    assert "index=1" in line and "received=app_name" in line and "expected=app" in line
    assert "derived=open_app[app]" in line
    assert "Notepad" not in line and "Paint" not in line


# ------------------------------------------------- real OPA authority (governed)


class _TestHello:
    """Stands in for the Windows Hello prompt; everything else is real."""

    verifier_id = "windows-hello"

    def verify(self, *, proposal, session_id):
        from jarvis.authority.verifier import (
            StrongVerificationResult,
            StrongVerificationStatus,
        )

        return StrongVerificationResult(
            status=StrongVerificationStatus.VERIFIED,
            verifier_id=self.verifier_id,
            verification_id=f"test-{proposal.fingerprint[:8]}",
            proposal_fingerprint=proposal.fingerprint,
            session_id=session_id,
            reason_codes=("test_verified",),
        )


@pytest.fixture
def governed(monkeypatch, tmp_path):
    opa = os.environ.get("JARVIS_TEST_OPA_BINARY") or "/home/claude/opa"
    if not Path(opa).is_file():
        pytest.skip("real OPA binary not available")
    from jarvis.authority.session import AuthoritySession
    from jarvis.capabilities import authority_bridge

    monkeypatch.setenv("JARVIS_OPA_PATH", opa)
    monkeypatch.setenv("JARVIS_AUTHORITY_AUDIT_DB", str(tmp_path / "audit.sqlite3"))
    monkeypatch.setattr(authority_bridge, "WindowsHelloVerifier", _TestHello)
    session = AuthoritySession(
        session_id="wts:1",
        windows_session_id=1,
        windows_user_sid_hash="owner",
        active_unlocked=True,
        generation=0,
        created_at_monotonic=1.0,
    )
    broker = authority_bridge.CapabilityAuthorityBroker(
        session_provider=types.SimpleNamespace(
            current_session=lambda: session, close=lambda: None
        )
    )
    world = _world(monkeypatch, broker)
    yield world
    broker.close()


@pytest.mark.asyncio
async def test_governed_mute_and_open_with_real_policy(governed):
    result = await governed.say(
        "Okay, now mute and open Notepad.",
        hint="planner",
        actions=[act("mute_master_volume"), act("open_app", {"app_name": "Notepad"})],
    )
    assert result["ok"] is True, result
    assert governed.audio.calls == [("set_mute", True)]
    assert governed.lifecycle.calls == [("open", "Notepad")]


@pytest.mark.asyncio
async def test_governed_open_then_close_with_real_policy(governed):
    result = await governed.say(
        "Open calculator then close calculator.",
        hint="planner",
        actions=[
            act("open_app", {"app_name": "Calculator"}, "then"),
            act(
                "close_app",
                {"app_name": "Calculator"},
                "Open calculator then close calculator",
            ),
        ],
    )
    assert result["ok"] is True, result
    assert governed.lifecycle.calls == [("open", "Calculator"), ("close", "Calculator")]


@pytest.mark.asyncio
async def test_w7_model_filled_follow_up_target_must_match_verified_context(live):
    await live.say("Notepad open karo.")
    live.lifecycle.calls.clear()
    await live.say(
        "आप क्लोज कर दो।",
        hint="close_app",
        params=json.dumps({"app_name": "Calculator"}),
        reference="previous_target",
    )
    assert ("close", "Calculator") not in live.lifecycle.calls


# ------------------------------------------------ provider timeout diagnostics


@pytest.mark.asyncio
async def test_provider_deadline_reports_how_far_the_request_got(caplog):
    """A real httpx request to a local server that never answers in time: the
    log must say the request was SENT and no headers arrived (provider still
    computing), instead of an unexplained deadline (13 Dec run)."""

    import asyncio
    import logging
    import threading
    import time
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    import pydantic

    from jarvis.hands.provider_adapters import (
        GeminiStructuredOutputClient,
        build_gemini_http_client,
    )
    from jarvis.hands.provider_limits import GEMINI_PLANNER_COOLDOWN

    class Slow(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers.get("content-length", 0)))
            time.sleep(1.5)
            self.send_response(200)
            self.end_headers()

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Slow)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    http = build_gemini_http_client()
    url = f"http://127.0.0.1:{server.server_address[1]}/v1beta/interactions"

    class Interactions:
        async def create(self, **kwargs):
            await http.post(url, content=b"{}")

    class Plan(pydantic.BaseModel):
        value: int = 0

    gemini = GeminiStructuredOutputClient(
        client=types.SimpleNamespace(
            aio=types.SimpleNamespace(interactions=Interactions())
        ),
        model="gemini-test",
        http_client=http,
    )
    GEMINI_PLANNER_COOLDOWN.note_success()
    caplog.set_level(logging.INFO, logger="jarvis.hands.provider_adapters")
    try:
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(
                gemini.parse_with_telemetry(
                    system_prompt="s", input_payload={}, response_model=Plan
                ),
                0.4,
            )
    finally:
        await http.aclose()
        server.shutdown()
    line = next(
        r.getMessage()
        for r in caplog.records
        if "ended without a response" in r.getMessage()
    )
    assert "outcome=cancelled" in line
    assert "new_connection=True" in line
    assert "sent_ms=-" not in line  # the request was sent
    assert "headers_ms=-" in line  # ...and no response headers arrived
    assert GEMINI_PLANNER_COOLDOWN.remaining_s() == 0
