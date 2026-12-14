"""Performance batch on the real governed Hands path (planner is a recording fake)."""

from __future__ import annotations

import json

import pytest
from test_windows_practical_commands import (  # noqa: F401 - pytest fixture import
    APPS,
    world,
)

from jarvis.hands.contracts import PlannedAction
from jarvis.hands.contracts import PlannerTurn as HandsPlannerDecision
from jarvis.hands.entities import AppEntityResolver


class RecordingPlanner:
    provider_name = "test"
    model_name = "test-model"

    def __init__(self, decisions):
        self.decisions = list(decisions)
        self.routes = 0
        self.plans = []

    async def route(self, **kwargs):
        self.routes += 1
        return ("app_lifecycle",)

    async def next_action(self, **kwargs):
        self.plans.append([item.operation for item in kwargs["candidate_operations"]])
        return self.decisions.pop(0)


def _close(app: str, span: str | None = None) -> HandsPlannerDecision:
    # A real planner returns its requirement ledger on the first turn (14 Dec
    # 2026 contract); without one JARVIS can never report success.
    return HandsPlannerDecision(
        action=PlannedAction(
            operation="close_app", parameters={"app": app}, evidence=f"close {app}"
        ),
        requirements=(
            {
                "span": span or f"shut {app}",
                "operation": "close_app",
                "target": app,
            },
        ),
    )


@pytest.fixture
def planner_world(world, monkeypatch):  # noqa: F811
    monkeypatch.setenv("JARVIS_HANDS_HINT_ROUTING", "1")

    def install(decisions):
        planner = RecordingPlanner(decisions)
        world.tools._runtime._hands_planner = planner
        return planner

    world.install_planner = install
    return world


@pytest.mark.asyncio
async def test_single_request_hint_replaces_the_routing_call(planner_world):
    # "shut Notepad" is outside the deterministic grammar, so the planner runs; the
    # realtime model's hint names close_app, so no separate routing call is made.
    planner = planner_world.install_planner(
        [_close("Notepad"), HandsPlannerDecision(goal_complete=True)]
    )
    await planner_world.say("open Notepad")
    result = await planner_world.say("shut Notepad", hint="close_app")
    assert result["ok"] is True
    assert planner.routes == 0
    assert "close_app" in planner.plans[0]


@pytest.mark.asyncio
async def test_hint_routing_is_off_by_default(planner_world, monkeypatch):
    monkeypatch.delenv("JARVIS_HANDS_HINT_ROUTING")
    planner = planner_world.install_planner(
        [_close("Notepad"), HandsPlannerDecision(goal_complete=True)]
    )
    await planner_world.say("open Notepad")
    await planner_world.say("shut Notepad", hint="close_app")
    assert planner.routes == 1


@pytest.mark.asyncio
async def test_compound_request_keeps_semantic_routing(planner_world):
    planner = planner_world.install_planner(
        [HandsPlannerDecision(clarification_question="Which one first?")]
    )
    result = await planner_world.say("shut Notepad and Paint", hint="close_app")
    assert planner.routes == 1
    assert result["status"] == "clarification_required"


@pytest.mark.asyncio
async def test_hint_clarification_widens_routing_once(planner_world):
    planner = planner_world.install_planner(
        [
            HandsPlannerDecision(clarification_question="narrowed?"),
            _close("Notepad"),
            HandsPlannerDecision(goal_complete=True),
        ]
    )
    await planner_world.say("open Notepad")
    result = await planner_world.say("shut Notepad", hint="close_app")
    assert planner.routes == 1
    assert result["ok"] is True


@pytest.mark.asyncio
async def test_incomplete_transcripts_never_reach_the_planner(planner_world):
    planner = planner_world.install_planner([])
    for text in ("jueves", "jardín", "Jarvis, open"):
        result = await planner_world.say(text, hint="open_app")
        assert result["status"] == "clarification_required"
        assert result["execution_outcome"] == "not_started"
    assert planner.routes == 0 and planner.plans == []


@pytest.mark.asyncio
async def test_contextual_close_reuses_the_verified_identity(
    planner_world, monkeypatch
):
    calls = []
    original = AppEntityResolver.resolve

    def counting(self, *args, **kwargs):
        calls.append(args[0] if args else kwargs.get("app_query"))
        return original(self, *args, **kwargs)

    monkeypatch.setattr(AppEntityResolver, "resolve", counting)
    await planner_world.say("open Calculator")
    opened_grounding = len(calls)
    result = await planner_world.say("Okay. Close it.")
    assert result["ok"] is True
    assert len(calls) == opened_grounding  # no fuzzy re-grounding for "it"
    assert planner_world.lifecycle.calls[-1] == ("close", "Calculator")
    assert planner_world.authority.events[-3:] == [
        "authorize:close_app",
        "consume",
        "audit:succeeded",
    ]


@pytest.mark.asyncio
async def test_verified_identity_never_widens_to_a_different_app(planner_world):
    # A stale or forged identity name that differs from the derived parameter is not
    # trusted; the normal grounding path runs instead.
    from jarvis.voice.hands_fast_path import execute_fast_hint

    planner_world.conversation.begin_user_activity()
    from jarvis.conversation import ConversationRole

    planner_world.conversation.accept_turn(ConversationRole.USER, "close it")
    orchestrator = planner_world.tools._build_orchestrator(lambda: True, ledger=[])
    resolved = []
    original = AppEntityResolver.resolve

    def counting(self, *args, **kwargs):
        resolved.append(1)
        return original(self, *args, **kwargs)

    from jarvis.hands import entities

    entities.AppEntityResolver.resolve = counting
    try:
        await execute_fast_hint(
            orchestrator,
            session_id=planner_world.conversation.session_id,
            goal="close it",
            recent_user_turns=("open Paint",),
            operation_hint="close_app",
            parameters={"app": "Paint"},
            transcript_admitted=True,
            verified_identity={"display_name": "Calculator", "app_id": APPS[0].app_id},
        )
    finally:
        entities.AppEntityResolver.resolve = original
    assert resolved  # mismatch -> grounding ran


def test_hint_route_group_requires_a_unique_owner():
    from jarvis.voice.hands_orchestrator import VoiceHandsOrchestrator

    class Group:
        def __init__(self, key, ops):
            self.key = key
            self.operations = tuple(type("Op", (), {"operation": op})() for op in ops)

    groups = (Group("audio", ["mute_master_volume"]), Group("apps", ["open_app"]))
    assert VoiceHandsOrchestrator._hinted_route_group("open_app", groups) == "apps"
    assert VoiceHandsOrchestrator._hinted_route_group("planner", groups) is None
    assert VoiceHandsOrchestrator._hinted_route_group("unknown_op", groups) is None
    shared = groups + (Group("other", ["open_app"]),)
    assert VoiceHandsOrchestrator._hinted_route_group("open_app", shared) is None


@pytest.mark.asyncio
async def test_goal_timer_reports_path_and_outcome(planner_world, caplog):
    import logging

    caplog.set_level(logging.INFO, logger="jarvis.perf")
    await planner_world.say("open Calculator")
    lines = [
        r.getMessage() for r in caplog.records if "scope=hands_goal" in r.getMessage()
    ]
    assert lines and "path=canonical_transcript" in lines[-1]
    assert "claim_transcript_ms=" in lines[-1] and "outcome=succeeded" in lines[-1]
    capability = [
        r.getMessage() for r in caplog.records if "scope=capability" in r.getMessage()
    ]
    assert capability and "authorize_ms=" in capability[-1]
    assert (
        "execute_and_verify_ms=" in capability[-1]
        and "audit_result_ms=" in capability[-1]
    )


@pytest.mark.asyncio
async def test_denied_and_invalid_requests_are_timed(planner_world, caplog):
    import logging

    from jarvis.capabilities.authority_bridge import CapabilityAuthorizationError

    caplog.set_level(logging.INFO, logger="jarvis.perf")

    def deny(prepared):
        raise CapabilityAuthorizationError("denied for test")

    planner_world.authority.authorize = deny
    await planner_world.say("open Calculator")
    lines = [
        r.getMessage() for r in caplog.records if "scope=capability" in r.getMessage()
    ]
    assert "outcome=denied" in lines[-1]
    result = planner_world.tools._runtime.execute_operation(
        session_id="x", operation="no_such_operation", parameters={}
    )
    assert result.status.value == "invalid"


@pytest.mark.asyncio
async def test_outcome_unknown_is_timed(planner_world, caplog):
    import logging

    caplog.set_level(logging.INFO, logger="jarvis.perf")

    def explode(prepared):
        raise RuntimeError("COM failure after invoke")

    runtime = planner_world.tools._runtime
    executor = next(
        item for item in runtime._executors.values() if "open_app" in item.operations
    )
    executor.execute = explode
    result = await planner_world.say("open Calculator")
    assert result["status"] == "outcome_unknown"
    lines = [
        r.getMessage() for r in caplog.records if "scope=capability" in r.getMessage()
    ]
    assert "outcome=outcome_unknown" in lines[-1]
    assert json.dumps(result)  # serialisable for the model
