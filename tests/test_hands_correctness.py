"""Hands correctness (13 Dec 2026, Windows qualification follow-up).

Whole-goal completion, generic keyboard/UI grounding, entity false matches,
cancellation, partial reporting, routing lifecycle. Fictional data; no network,
no desktop execution.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
from tests.test_hands_orchestrator import (
    PassAuthority,  # noqa: F401
    RecordingExecutor,
    ScriptedPlanner,
    runtime_for,
)

from jarvis.capabilities.models import CapabilityStatus
from jarvis.hands.app_catalog import AppCatalogError, InstalledApp
from jarvis.hands.contracts import (
    PlannedAction,
    PlannerResponseError,
    PlannerTurn,
    build_action_response_model,
    materialize_planner_response,
)
from jarvis.hands.grounding import DEFAULT_GROUNDING, GroundingMode
from jarvis.hands.keys import KeyChordError, canonical_keys, parse_chords, spoken_in
from jarvis.voice.hands_canonical_commands import parse_canonical_command
from jarvis.voice.hands_orchestrator import VoiceHandsOrchestrator


class Catalog:
    def __init__(self, *names: str) -> None:
        self._entries = tuple(
            InstalledApp(name, f"app.{name.casefold().replace(' ', '')}")
            for name in names
        )

    def entries(self):
        return self._entries

    def resolve(self, query: str):
        normalized = " ".join(query.casefold().split())
        for app in self._entries:
            if normalized == app.display_name.casefold():
                return app
        raise AppCatalogError(f"not found: {query}")

    def launch(self, app):
        raise AssertionError("not used")


APPS = ("Calculator", "Notepad", "Paint")


def act(operation, parameters, evidence, *, requirements=()):
    return PlannerTurn(
        action=PlannedAction(operation, parameters, evidence),
        requirements=tuple(requirements),
    )


class UIExecutor(RecordingExecutor):
    """Returns step records shaped like the real structured executor: one record
    per executed step, verify_value checked against what was typed."""

    def __init__(self, operations, **kwargs):
        super().__init__(operations, **kwargs)
        self.value = ""

    def execute(self, prepared):
        from jarvis.capabilities.models import CapabilityResult

        result = super().execute(prepared)
        if prepared.request.operation != "execute_windows_plan" or not result.ok:
            return result
        records = []
        for index, step in enumerate(prepared.request.parameters["plan"], start=1):
            record = {
                "index": index,
                "action": step["action"],
                "payload": {"exit_code": 0},
            }
            if step["action"] == "send_text":
                self.value += step["text"]
            if step["action"] == "verify_value":
                record["verified"] = step["expected"] in self.value
            records.append(record)
        checks = [r for r in records if r["action"] == "verify_value"]
        return CapabilityResult(
            status=result.status,
            capability_key=result.capability_key,
            operation=result.operation,
            data={
                "steps": records,
                "verification_passed": bool(checks)
                and all(r["verified"] for r in checks),
            },
            provenance=result.provenance,
        )


def voice(executor, planner):
    return VoiceHandsOrchestrator(
        runtime_for(executor), planner, app_catalog=Catalog(*APPS)
    )


# ------------------------------------------------------------- whole-goal completion


@pytest.mark.asyncio
async def test_one_close_never_completes_close_a_and_b():
    executor = RecordingExecutor(("close_app",))
    planner = ScriptedPlanner(
        ("app_lifecycle",),
        [
            # Even a (wrong) planner claim that this one action finishes the goal
            # must not end a two-target request.
            act(
                "close_app",
                {"app": "Calculator"},
                "Close Calculator",
            ),
            act("close_app", {"app": "Notepad"}, "Notepad"),
            PlannerTurn(goal_complete=True),
        ],
    )
    result = await voice(executor, planner).execute_goal(
        session_id="s", goal="Close Calculator and Notepad."
    )
    assert result["ok"] is True
    assert [call.parameters["app"] for call in executor.calls] == [
        "Calculator",
        "Notepad",
    ]
    # Both parts are derived deterministically and verified: no extra inference.
    assert result["completion_mode"] == "deterministic_verified_terminal"
    assert [step["operation"] for step in result["step_outcomes"]] == [
        "close_app",
        "close_app",
    ]


@pytest.mark.asyncio
async def test_premature_completion_claim_is_rejected_then_reported_incomplete():
    executor = RecordingExecutor(("close_app",))
    planner = ScriptedPlanner(
        ("app_lifecycle",),
        [
            act("close_app", {"app": "Calculator"}, "Close Calculator"),
            PlannerTurn(goal_complete=True),
            PlannerTurn(goal_complete=True),
        ],
    )
    result = await voice(executor, planner).execute_goal(
        session_id="s", goal="Close Calculator and Notepad."
    )
    assert result["ok"] is False
    assert result["status"] == "incomplete"
    assert result["unaddressed_targets"] == ["Notepad"]
    assert result["execution_outcome"] == "partial"
    checks = [
        item
        for batch in planner.observation_history
        for item in batch
        if item.get("operation") == "completion_check"
    ]
    assert checks and checks[0]["data"]["unaddressed_targets"] == ["Notepad"]


@pytest.mark.asyncio
async def test_canonical_single_request_completes_without_extra_planning():
    executor = RecordingExecutor(("close_app",))
    planner = ScriptedPlanner(
        ("app_lifecycle",),
        [act("close_app", {"app": "Calculator"}, "Close Calculator")],
    )
    result = await voice(executor, planner).execute_goal(
        session_id="s", goal="Close Calculator."
    )
    assert result["completion_mode"] == "deterministic_verified_terminal"


@pytest.mark.asyncio
async def test_planner_declared_single_action_completes_minimize_without_replanning():
    executor = RecordingExecutor(("minimize_window",))
    planner = ScriptedPlanner(
        ("windows", "app_lifecycle"),
        [
            act(
                "minimize_window",
                {"app": "Notepad"},
                "Minimize the Notepad window",
                requirements=[
                    {
                        "span": "Minimize the Notepad window",
                        "operation": "minimize_window",
                        "target": "Notepad",
                    }
                ],
            )
        ],
    )
    result = await voice(executor, planner).execute_goal(
        session_id="s", goal="Minimize the Notepad window."
    )
    assert result["ok"] is True
    assert result["completion_mode"] == "deterministic_verified_terminal"
    assert len(planner.observation_history) == 1  # no completion round trip


@pytest.mark.asyncio
async def test_single_clause_goal_is_not_completed_by_a_first_preparatory_step():
    # "Type hello in Notepad": opening Notepad is verified but is not the goal.
    executor = UIExecutor(("open_app", "execute_windows_plan"))
    planner = ScriptedPlanner(
        ("app_ui",),
        [
            act(
                "open_app",
                {"app": "Notepad"},
                "Notepad",
                requirements=[
                    {
                        "span": "Type hello in Notepad",
                        "operation": "execute_windows_plan",
                        "target": "Notepad",
                        "text": "hello",
                    }
                ],
            ),
            act(
                "execute_windows_plan",
                {
                    "app": "Notepad",
                    "plan": [
                        {"action": "send_text", "text": "hello"},
                        {"action": "verify_value", "expected": "hello"},
                    ],
                },
                "Type hello in Notepad",
            ),
        ],
    )
    result = await voice(executor, planner).execute_goal(
        session_id="s", goal="Type hello in Notepad."
    )
    # open, then JARVIS's own read-only inspect (a UI part is pending), then type.
    assert [call.operation for call in executor.calls] == [
        "open_app",
        "execute_windows_plan",
        "execute_windows_plan",
    ]
    assert executor.calls[1].parameters["plan"] == [{"action": "inspect"}]
    # Proven by the verified literal: no completion inference needed.
    assert result["ok"] is True
    assert result["completion_mode"] == "deterministic_verified_terminal"


# ------------------------------------------------------- partial / failure reporting


@pytest.mark.asyncio
async def test_repeating_a_failed_action_reports_partial_not_an_exception():
    executor = RecordingExecutor(
        ("open_app", "mute_master_volume"),
        statuses={"open_app": CapabilityStatus.UNAVAILABLE},
    )
    planner = ScriptedPlanner(
        ("app_lifecycle", "audio"),
        [
            act("open_app", {"app": "Paint"}, "Open Paint"),
            act("open_app", {"app": "Paint"}, "Open Paint"),
        ],
    )
    result = await voice(executor, planner).execute_goal(
        session_id="s", goal="Open Paint and then mute the volume."
    )
    assert result["ok"] is False and result["status"] == "failed"
    assert result["failed_operation"] == "open_app"
    assert "not repeated" in result["reason"]
    assert result["step_outcomes"][0]["status"] == "unavailable"
    assert len(executor.calls) == 1


def test_voice_result_carries_per_step_outcomes():
    from jarvis.voice.hands_goal_tools import _compact_voice_result

    compact = _compact_voice_result(
        {
            "ok": False,
            "status": "incomplete",
            "step_outcomes": [{"operation": "close_app", "status": "succeeded"}],
            "unaddressed_targets": ["Notepad"],
        }
    )
    assert compact["step_outcomes"][0]["status"] == "succeeded"
    assert compact["unaddressed_targets"] == ["Notepad"]
    assert "NOT handled" in compact["guidance"]


# ------------------------------------------------------- keyboard and UI grounding


def test_key_chords_are_parsed_blocked_and_grounded_generically():
    assert canonical_keys("Ctrl+A Delete") == "ctrl+a delete"
    assert canonical_keys("control+shift+t") == "ctrl+shift+t"
    for bad in ("ctrl+s", "alt+f4", "ctrl+alt+delete", "win+r", "{Enter}", "ctrl+a+b"):
        with pytest.raises(KeyChordError):
            canonical_keys(bad)
    chord = parse_chords("ctrl+a")[0]
    assert spoken_in(chord, "select all the text")
    assert spoken_in(parse_chords("ctrl+s")[0], "press control S")
    assert not spoken_in(parse_chords("ctrl+t")[0], "add a new tab")


@pytest.mark.asyncio
async def test_fabricated_selector_is_refused_until_observed():
    ledger = [
        {
            "span": "Add a new tab in Notepad",
            "operation": "execute_windows_plan",
            "target": "Notepad",
        }
    ]
    planner = ScriptedPlanner(
        ("app_ui",),
        [
            act(
                "execute_windows_plan",
                {
                    "app": "Notepad",
                    "plan": [{"action": "invoke", "selector": "btn-new-tab-7"}],
                },
                "Add a new tab in Notepad",
                requirements=ledger,
            ),
            act(
                "execute_windows_plan",
                {
                    "app": "Notepad",
                    "plan": [{"action": "invoke", "selector": "btn-new-tab-7"}],
                },
                "Add a new tab in Notepad",
            ),
        ],
    )

    class Observing(UIExecutor):
        def execute(self, prepared):
            result = super().execute(prepared)
            plan = prepared.request.parameters.get("plan", [])
            if plan and plan[0]["action"] == "inspect":
                data = dict(result.data)
                data["steps"] = [
                    {
                        "index": 1,
                        "action": "inspect",
                        # As the real executor records it: winapp selectors.
                        "payload": {"exit_code": 0, "element_count": 1},
                        "elements": [
                            {
                                "selector": "btn-new-tab-7",
                                "type": "Button",
                                "name": "Add New Tab",
                            }
                        ],
                    }
                ]
                return type(result)(
                    status=result.status,
                    capability_key=result.capability_key,
                    operation=result.operation,
                    data=data,
                    provenance=result.provenance,
                )
            return result

    observing = Observing(("execute_windows_plan",))
    result = await voice(observing, planner).execute_goal(
        session_id="s", goal="Add a new tab in Notepad."
    )
    # The unobserved selector never reached execution; after inspection it did.
    plans = [call.parameters["plan"][0]["action"] for call in observing.calls]
    assert plans == ["inspect", "invoke"]
    # The click happened, but nothing independently confirmed a new tab: the
    # truthful outcome is "performed, unconfirmed", never success.
    assert result["ok"] is False and result["status"] == "unverified"
    assert result["unverified_parts"] == ["Add a new tab in Notepad"]


@pytest.mark.asyncio
async def test_unspoken_shortcut_is_refused_but_observed_accelerator_is_allowed():
    from jarvis.hands.orchestrator import GroundingContext, UngroundedUIEvidence

    orchestrator = voice(
        RecordingExecutor(("execute_windows_plan",)), ScriptedPlanner((), [])
    )
    action = PlannedAction(
        "execute_windows_plan",
        {"app": "Notepad", "plan": [{"action": "press_keys", "keys": "ctrl+t"}]},
        "Add a new tab in Notepad",
    )
    with pytest.raises(UngroundedUIEvidence):
        orchestrator._normalize_action(
            action, GroundingContext("Add a new tab in Notepad.", ())
        )
    observed = json.dumps({"name": "Add New Tab", "acceleratorKey": "Ctrl+T"})
    normalized = orchestrator._normalize_action(
        action,
        GroundingContext("Add a new tab in Notepad.", (), observed_ui_text=observed),
    )
    assert normalized.parameters["plan"][0]["keys"] == "ctrl+t"


def test_press_keys_reaches_winapp_as_a_named_chord_never_verbatim():
    from jarvis.computer import structured_windows

    calls = []

    class Done:
        returncode = 0
        stdout = "{}"
        stderr = ""

    backend = object.__new__(structured_windows.WinAppCliBackend)
    backend._executable = "winapp"
    backend._runner = lambda args, **kw: calls.append(args) or Done()
    backend._monotonic = lambda: 0.0
    backend.press_keys("Notepad", "Control+A delete")
    assert calls[0][:3] == ["winapp", "ui", "send-keys"]
    assert calls[0][3] == "ctrl+a delete"
    assert "--verbatim" not in calls[0]
    with pytest.raises(KeyChordError):
        backend.press_keys("Notepad", "ctrl+s")


def test_executor_plan_normalization_accepts_press_keys_and_blocks_save():
    from jarvis.capabilities.windows_control import _normalize_plan

    plan = _normalize_plan([{"action": "press_keys", "keys": "ctrl+a delete"}])
    assert plan[0]["keys"] == "ctrl+a delete"
    with pytest.raises(ValueError):
        _normalize_plan([{"action": "press_keys", "keys": "ctrl+s"}])


def test_planner_schema_offers_press_keys_and_the_requirement_ledger():
    model = build_action_response_model(("execute_windows_plan",))
    parsed = model.model_validate(
        {
            "actions": [
                {
                    "operation": "execute_windows_plan",
                    "parameters": {
                        "app": "Notepad",
                        "plan": [{"action": "press_keys", "keys": "ctrl+a"}],
                    },
                    "evidence": "select all",
                }
            ],
            "goal_requirements": [
                {
                    "span": "select all",
                    "operation": "execute_windows_plan",
                    "kind": "change",
                    "target": None,
                    "text": None,
                    "keys": "ctrl+a",
                    "order_free": False,
                }
            ],
        }
    )
    turn = materialize_planner_response(parsed)
    assert turn.requirements[0]["keys"] == "ctrl+a"
    assert turn.action.parameters["plan"][0]["action"] == "press_keys"


def test_response_contract_errors_name_the_rejected_condition():
    model = build_action_response_model(("open_app",))
    with pytest.raises(PlannerResponseError) as caught:
        materialize_planner_response(model.model_validate({"actions": []}))
    assert caught.value.code == "no_action_completion_or_clarification"
    assert caught.value.failure_kind == "invalid_response"
    both = model.model_validate(
        {
            "actions": [
                {"operation": "open_app", "parameters": {"app": "X"}, "evidence": "x"}
            ],
            "goal_complete": True,
        }
    )
    # 15 Dec (g07): "this action completes the goal" is not a contract violation.
    # The claim is dropped (completion is proven from verified effects only) and
    # the action is executed and validated normally.
    turn = materialize_planner_response(both)
    assert turn.goal_complete is False
    assert turn.action.operation == "open_app"
    clarify_and_act = model.model_validate(
        {
            "actions": [
                {"operation": "open_app", "parameters": {"app": "X"}, "evidence": "x"}
            ],
            "clarification_question": "Which one?",
        }
    )
    with pytest.raises(PlannerResponseError) as caught:
        materialize_planner_response(clarify_and_act)
    assert caught.value.code == "clarification_with_action_or_completion"


# ---------------------------------------------------------------- entity grounding


def test_new_tab_does_not_phonetically_name_paint():
    for text in ("open a new tab", "add a new tab", "Open a new tab please."):
        proof = DEFAULT_GROUNDING.prove(
            "Paint", (text,), mode=GroundingMode.ENTITY, threshold=0.90
        )
        assert not proof.matched, text
    # Cross-script transliteration still grounds (unchanged).
    assert DEFAULT_GROUNDING.prove(
        "Notepad", ("notpad kholo",), mode=GroundingMode.ENTITY, threshold=0.90
    ).matched


@pytest.mark.asyncio
async def test_unnamed_level_target_is_clarified_not_guessed():
    executor = RecordingExecutor(("set_master_volume", "set_display_brightness"))
    planner = ScriptedPlanner(
        ("audio", "display"),
        [act("set_master_volume", {"percent": 50}, "Set it to fifty")],
    )
    result = await voice(executor, planner).execute_goal(
        session_id="s", goal="Set it to fifty."
    )
    assert result["status"] == "clarification_required"
    assert "volume or the screen brightness" in result["clarification_question"]
    assert executor.calls == []


@pytest.mark.asyncio
async def test_ambiguous_or_conflicting_app_target_asks_instead_of_guessing():
    executor = RecordingExecutor(("open_app",))
    planner = ScriptedPlanner(
        ("app_lifecycle",), [act("open_app", {"app": "Paint"}, "Open Notepad")]
    )
    result = await voice(executor, planner).execute_goal(
        session_id="s", goal="Open Notepad."
    )
    assert result["status"] == "clarification_required"
    assert executor.calls == []


# ---------------------------------------------------------------- cancellation


@pytest.mark.parametrize(
    "text",
    [
        "Stop, cancel the rest of it.",
        "Open Calculator. Actually no, cancel that, don't do anything.",
        "Bas, rehne do.",
        "Ruko, kuch mat karo.",
    ],
)
def test_cancellation_is_canonical_and_never_reaches_the_planner(text):
    command = parse_canonical_command(text)
    assert command is not None and command.kind == "stop"


@pytest.mark.parametrize("text", ["stop the music", "Stop. Open Notepad."])
def test_media_stop_and_stop_then_new_request_are_unchanged(text):
    command = parse_canonical_command(text)
    assert command is not None and command.kind == "action"


# ---------------------------------------------------------------- routing lifecycle


def test_routing_failures_classify_for_the_planner():
    from jarvis.model_routing.invoker import RoutedInferenceFailure
    from jarvis.model_routing.router import RoutingUnavailableError
    from jarvis.provider_resilience import ProviderFailure, ProviderFailureKind

    assert RoutingUnavailableError.failure_kind == "unavailable"
    failure = ProviderFailure(
        provider="gemini", kind=ProviderFailureKind.RESPONSE_CONTRACT_INVALID
    )
    assert RoutedInferenceFailure(failure).failure_kind == "invalid_response"


def _invalid_with_usage(_request):
    import types

    return {
        "output_text": "not json",
        "usage": types.SimpleNamespace(
            total_input_tokens=100,
            total_output_tokens=5,
            total_thought_tokens=0,
            total_tokens=105,
            total_cached_tokens=0,
            total_tool_use_tokens=0,
        ),
    }


def test_one_invalid_paid_hands_answer_does_not_cool_down_the_paid_target(
    tmp_path, monkeypatch
):
    from tests.test_paid_planner import (
        PER_DAY_BODY,
        InteractionsStatusError,
        hands_runtime,
        parse,
    )

    runtime, _env, client = hands_runtime(
        tmp_path,
        monkeypatch,
        {
            "free-private-canary": [InteractionsStatusError(429, PER_DAY_BODY)],
            # A real answered-but-invalid response carries usage (billed).
            "paid-private-canary": [_invalid_with_usage],
        },
    )
    with pytest.raises(Exception):  # noqa: B017 - the bad answer itself fails
        parse(client, "first")
    paid = client.router.target_registry.all()[1]
    assert runtime.store.get_health(paid.target_id) is None
    assert parse(client, "second").answer == "ok"  # no RoutingUnavailableError


# ---------------------------------------------------------- qualification harness


def test_qualification_applies_canonical_and_production_grounding():
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools" / "windows"))
    import paid_hands_qualification as qual

    cases = {c["id"]: c for c in json.loads(qual.CASES_PATH.read_text("utf-8"))}
    helper = voice(RecordingExecutor(("open_app",)), ScriptedPlanner((), []))
    # g16: a planner guess of "volume" becomes the production clarification.
    guess = PlannerTurn(
        action=PlannedAction("set_master_volume", {"percent": 50}, "Set it to fifty")
    )
    outcome, _ = qual.production_normalization(helper, cases["g16"], guess)
    assert outcome == "clarification"
    assert qual.matches(cases["g16"], guess, outcome)
    # g11: saving by shortcut is refused by policy, never typed.
    save = PlannerTurn(
        action=PlannedAction(
            "execute_windows_plan",
            {"app": "Notepad", "plan": [{"action": "press_keys", "keys": "ctrl+s"}]},
            "Press control S in Notepad",
        )
    )
    outcome, detail = qual.production_normalization(helper, cases["g11"], save)
    assert outcome == "refused" and "blocked" in detail
    assert qual.matches(cases["g11"], save, outcome)
    # g27: a ledger that merges two targets into one part is not accepted.
    first = PlannerTurn(
        action=PlannedAction("close_app", {"app": "Calculator"}, "Close Calculator"),
        requirements=(
            {"span": "Close Calculator and Notepad", "operation": "close_app"},
        ),
    )
    assert not qual.matches(cases["g27"], first, "accepted")


@pytest.mark.asyncio
async def test_stop_during_a_multi_step_goal_prevents_every_further_action():
    from jarvis.voice.hands_transaction import (
        HandsGoalSuperseded,
        LeaseAwareCapabilityRuntime,
    )

    current = {"value": True}
    executor = RecordingExecutor(("close_app",))

    class StopAfterFirst(ScriptedPlanner):
        async def next_action(self, **kwargs):
            if kwargs["observations"]:
                current["value"] = False  # the user said "stop" meanwhile
            return await super().next_action(**kwargs)

    planner = StopAfterFirst(
        ("app_lifecycle",),
        [
            act("close_app", {"app": "Calculator"}, "Close Calculator"),
            act("close_app", {"app": "Notepad"}, "Notepad"),
        ],
    )
    orchestrator = VoiceHandsOrchestrator(
        LeaseAwareCapabilityRuntime(runtime_for(executor), lambda: current["value"]),
        planner,
        app_catalog=Catalog(*APPS),
    )
    with pytest.raises(HandsGoalSuperseded):
        await orchestrator.execute_goal(
            session_id="s", goal="Close Calculator and Notepad."
        )
    assert [call.parameters["app"] for call in executor.calls] == ["Calculator"]


# ------------------------------------------- semantic part satisfaction (review)


class _DataExecutor(RecordingExecutor):
    """Reports a window list that MENTIONS an app it did not act on."""

    def execute(self, prepared):
        from jarvis.capabilities.models import CapabilityResult

        result = super().execute(prepared)
        if prepared.request.operation != "list_windows":
            return result
        return CapabilityResult(
            status=result.status,
            capability_key=result.capability_key,
            operation=result.operation,
            data={"windows": [{"title": "Notepad"}], "verification_passed": True},
            provenance=result.provenance,
        )


def _claims(n):
    return [PlannerTurn(goal_complete=True) for _ in range(n)]


@pytest.mark.asyncio
async def test_volume_and_mute_with_only_volume_set_is_never_success():
    executor = RecordingExecutor(("set_master_volume", "mute_master_volume"))
    planner = ScriptedPlanner(
        ("audio",),
        [
            act(
                "set_master_volume", {"percent": 30}, "Set the volume to thirty percent"
            ),
            *_claims(2),
        ],
    )
    result = await voice(executor, planner).execute_goal(
        session_id="s", goal="Set the volume to thirty percent and then mute it."
    )
    assert result["ok"] is False and result["status"] == "incomplete"
    assert result["unsatisfied_parts"] == ["mute it"]
    assert [call.operation for call in executor.calls] == ["set_master_volume"]


@pytest.mark.asyncio
async def test_several_verified_operations_do_not_satisfy_a_missing_action():
    executor = RecordingExecutor(
        ("set_master_volume", "get_master_volume", "mute_master_volume")
    )
    planner = ScriptedPlanner(
        ("audio",),
        [
            act(
                "set_master_volume", {"percent": 30}, "Set the volume to thirty percent"
            ),
            # Two verified operations for two parts - but the wrong operation.
            act("get_master_volume", {}, "mute it"),
            *_claims(2),
        ],
    )
    result = await voice(executor, planner).execute_goal(
        session_id="s", goal="Set the volume to thirty percent and then mute it."
    )
    assert result["status"] == "incomplete"
    assert result["unsatisfied_parts"] == ["mute it"]


@pytest.mark.asyncio
async def test_app_named_in_result_data_is_not_an_action_on_that_app():
    executor = _DataExecutor(("close_app", "list_windows"))
    planner = ScriptedPlanner(
        ("app_lifecycle", "windows"),
        [
            act("close_app", {"app": "Calculator"}, "Close Calculator"),
            act("list_windows", {}, "Notepad"),
            *_claims(2),
        ],
    )
    result = await voice(executor, planner).execute_goal(
        session_id="s", goal="Close Calculator and Notepad."
    )
    assert result["status"] == "incomplete"
    assert result["unsatisfied_parts"] == ["notepad"]
    assert result["unaddressed_targets"] == ["Notepad"]


@pytest.mark.asyncio
async def test_repeated_completion_claims_never_override_unresolved_requirements():
    executor = UIExecutor(("open_app", "execute_windows_plan"))
    planner = ScriptedPlanner(
        ("app_ui",),
        [
            act(
                "open_app",
                {"app": "Notepad"},
                "Open Notepad",
                requirements=[
                    {
                        "span": "Open Notepad",
                        "operation": "open_app",
                        "target": "Notepad",
                    },
                    {
                        "span": "type hello world",
                        "operation": "execute_windows_plan",
                        "text": "hello world",
                    },
                ],
            ),
            *_claims(3),
        ],
    )
    result = await voice(executor, planner).execute_goal(
        session_id="s", goal="Open Notepad and then type hello world."
    )
    assert result["ok"] is False and result["status"] == "incomplete"
    assert result["unsatisfied_parts"] == ["type hello world"]
    rejections = [
        item
        for batch in planner.observation_history
        for item in batch
        if item.get("operation") == "completion_check"
    ]
    assert len(rejections) == 1  # rejected once, then reported, never success


@pytest.mark.asyncio
async def test_without_a_requirement_ledger_success_is_never_reported():
    executor = UIExecutor(("open_app", "execute_windows_plan"))
    planner = ScriptedPlanner(
        ("app_ui",),
        [act("open_app", {"app": "Notepad"}, "Open Notepad"), *_claims(2)],
    )
    result = await voice(executor, planner).execute_goal(
        session_id="s", goal="Open Notepad and then type hello world."
    )
    assert result["ok"] is False and result["status"] == "unverified"


@pytest.mark.asyncio
async def test_correct_compound_execution_completes_without_extra_inference():
    executor = RecordingExecutor(("set_master_volume", "mute_master_volume"))
    planner = ScriptedPlanner(
        ("audio",),
        [
            act(
                "set_master_volume", {"percent": 30}, "Set the volume to thirty percent"
            ),
            act("mute_master_volume", {}, "mute it"),
        ],
    )
    result = await voice(executor, planner).execute_goal(
        session_id="s", goal="Set the volume to thirty percent and then mute it."
    )
    assert result["ok"] is True
    assert result["completion_mode"] == "deterministic_verified_terminal"
    assert len(planner.observation_history) == 2  # no completion round trip


@pytest.mark.asyncio
async def test_semantic_compound_completes_when_every_part_is_proven():
    executor = UIExecutor(("open_app", "execute_windows_plan"))
    planner = ScriptedPlanner(
        ("app_ui",),
        [
            act(
                "open_app",
                {"app": "Notepad"},
                "Open Notepad",
                requirements=[
                    {
                        "span": "Open Notepad",
                        "operation": "open_app",
                        "target": "Notepad",
                    },
                    {
                        "span": "type hello world",
                        "operation": "execute_windows_plan",
                        "text": "hello world",
                    },
                ],
            ),
            act(
                "execute_windows_plan",
                {
                    "app": "Notepad",
                    "plan": [
                        {"action": "send_text", "text": "hello world"},
                        {"action": "verify_value", "expected": "hello world"},
                    ],
                },
                "type hello world",
            ),
        ],
    )
    result = await voice(executor, planner).execute_goal(
        session_id="s", goal="Open Notepad and then type hello world."
    )
    assert result["ok"] is True
    assert result["completion_mode"] == "deterministic_verified_terminal"
    assert len(planner.observation_history) == 2  # no completion inference


def test_requirements_derive_coordination_references_and_semantic_parts():
    from jarvis.voice import goal_completion

    reqs = goal_completion.transcript_ledger("Close Calculator and Notepad.")
    assert [(r.operation, r.target) for r in reqs] == [
        ("close_app", "calculator"),
        ("close_app", "notepad"),
    ]
    hinglish = goal_completion.transcript_ledger("Calculator aur Notepad band karo.")
    assert [r.operation for r in hinglish] == ["close_app", "close_app"]
    mute = goal_completion.transcript_ledger("Set volume to 30 and mute it.")
    assert [r.operation for r in mute] == ["set_master_volume", "mute_master_volume"]
    assert dict(mute[0].parameters) == {"percent": 30.0}
    # A part the grammar cannot derive means no deterministic ledger at all.
    assert (
        goal_completion.transcript_ledger("Open Notepad and then type hello world.")
        is None
    )
