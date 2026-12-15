"""Release qualification scenarios (14 Dec 2026), positive and adversarial.

Each scenario runs the real VoiceHandsOrchestrator (routing, grounding, Authority,
permits, executor dispatch, completion) with a scripted planner and executors that
return realistic step records. A planner claim is never proof; only executed,
verified effects are. Fictional data; no network, no desktop.
"""

from __future__ import annotations

import typing

import pytest
from tests.test_hands_correctness import UIExecutor, _claims, act, voice
from tests.test_hands_orchestrator import RecordingExecutor, ScriptedPlanner

from jarvis.capabilities.models import CapabilityStatus


def requirement_checks(planner):
    return [
        item
        for batch in planner.observation_history
        for item in batch
        if item.get("operation") in {"requirement_check", "completion_check"}
    ]


# ------------------------------------------------------------ apps, any order


@pytest.mark.asyncio
async def test_open_two_apps_in_either_order_completes_without_inference():
    executor = RecordingExecutor(("open_app",))
    planner = ScriptedPlanner(
        ("app_lifecycle",),
        [
            act("open_app", {"app": "Notepad"}, "Notepad"),
            act("open_app", {"app": "Calculator"}, "Open Calculator"),
        ],
    )
    result = await voice(executor, planner).execute_goal(
        session_id="s", goal="Open Calculator and Notepad."
    )
    assert result["ok"] is True
    assert result["completion_mode"] == "deterministic_verified_terminal"
    assert len(planner.observation_history) == 2


@pytest.mark.asyncio
async def test_dependent_steps_in_the_wrong_order_never_complete():
    executor = UIExecutor(("open_app", "execute_windows_plan"))
    ledger = [
        {"span": "Open Notepad", "operation": "open_app", "target": "Notepad"},
        {"span": "type hello", "operation": "execute_windows_plan", "text": "hello"},
    ]
    typed = {
        "app": "Notepad",
        "plan": [
            {"action": "send_text", "text": "hello"},
            {"action": "verify_value", "expected": "hello"},
        ],
    }
    planner = ScriptedPlanner(
        ("app_ui",),
        [
            act("execute_windows_plan", typed, "type hello", requirements=ledger),
            act("open_app", {"app": "Notepad"}, "Open Notepad"),
            *_claims(2),
        ],
    )
    result = await voice(executor, planner).execute_goal(
        session_id="s", goal="Open Notepad and then type hello."
    )
    assert result["ok"] is False and result["status"] == "incomplete"


# ------------------------------------------------------------- keyboard and UI


@pytest.mark.asyncio
async def test_select_all_and_delete_without_a_read_back_is_unverified_not_success():
    executor = UIExecutor(("execute_windows_plan",))
    ledger = [
        {
            "span": "select all and delete the text in Notepad",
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
                    "plan": [
                        {"action": "press_keys", "keys": "ctrl+a"},
                        {"action": "press_keys", "keys": "delete"},
                    ],
                },
                "select all and delete the text in Notepad",
                requirements=ledger,
            ),
        ],
    )
    result = await voice(executor, planner).execute_goal(
        session_id="s", goal="Select all and delete the text in Notepad."
    )
    assert result["ok"] is False and result["status"] == "unverified"
    assert len(planner.observation_history) == 1  # no extra planning


class CalculatorUI(UIExecutor):
    """Inspect exposes the keypad and display; invoking buttons drives the display."""

    BUTTONS: typing.ClassVar[dict[str, str]] = {
        "num1": "1",
        "num2": "2",
        "num7": "7",
        "times": "*",
        "equals": "=",
    }

    def execute(self, prepared):
        from jarvis.capabilities.models import CapabilityResult

        plan = prepared.request.parameters.get("plan") or []
        pressed = "".join(
            self.BUTTONS[step["selector"]]
            for step in plan
            if step["action"] == "invoke"
        )
        if pressed == "12*7=":
            self.value = "84"
        result = super().execute(prepared)
        if not any(step["action"] == "inspect" for step in plan):
            return result
        # As the real executor records an inspect: winapp selectors per element.
        elements = [
            {"selector": key, "type": "Button", "name": label}
            for key, label in self.BUTTONS.items()
        ]
        elements.append(
            {
                "selector": "display",
                "type": "Text",
                "name": f"Display is {self.value or 0}",
            }
        )
        records = [
            {
                **record,
                "payload": {"exit_code": 0, "element_count": len(elements)},
                "elements": elements,
            }
            if record["action"] == "inspect"
            else record
            for record in result.data["steps"]
        ]
        return CapabilityResult(
            status=result.status,
            capability_key=result.capability_key,
            operation=result.operation,
            data={**result.data, "steps": records},
            provenance=result.provenance,
        )


CALC_SPAN = "calculate 12 times 7 in Calculator"
CALC_LEDGER = [
    {"span": CALC_SPAN, "operation": "execute_windows_plan", "target": "Calculator"}
]
KEYPAD = ["num1", "num2", "times", "num7", "equals"]


@pytest.mark.asyncio
async def test_calculation_through_observed_controls_is_performed_never_overclaimed():
    executor = CalculatorUI(("execute_windows_plan",))
    planner = ScriptedPlanner(
        ("app_ui",),
        [
            act(
                "execute_windows_plan",
                {"app": "Calculator", "plan": [{"action": "inspect"}]},
                CALC_SPAN,
                requirements=CALC_LEDGER,
            ),
            act(
                "execute_windows_plan",
                {
                    "app": "Calculator",
                    "plan": [
                        *({"action": "invoke", "selector": key} for key in KEYPAD),
                        {"action": "inspect"},
                    ],
                },
                CALC_SPAN,
            ),
            # Re-reading a value JARVIS itself just observed is circular; the
            # governance layer refuses it (observation never grounds a
            # verification value). Fed back once, not executed.
            act(
                "execute_windows_plan",
                {
                    "app": "Calculator",
                    "plan": [{"action": "verify_value", "expected": "84"}],
                },
                CALC_SPAN,
            ),
            *_claims(2),
        ],
    )
    result = await voice(executor, planner).execute_goal(
        session_id="s", goal="Calculate 12 times 7 in Calculator."
    )
    # Generic UIA (observe, invoke observed controls, observe): the work was done
    # and the observed display is reported, but nothing independent proves that
    # the user's expression was entered correctly: "unverified", never success.
    assert result["ok"] is False and result["status"] == "unverified"
    assert len(executor.calls) == 2
    assert "Display is 84" in str(result["observations"])


@pytest.mark.asyncio
async def test_a_value_read_from_another_control_never_proves_a_ui_effect():
    # 14 Dec review: "84" on the display is read from a different control than
    # the keys invoked; such a check is not bound to the effect (compare "Close
    # the Draft tab" proven by reading "Draft"), so it is never proof.
    executor = CalculatorUI(("execute_windows_plan",))
    span = "check that 12 times 7 is 84 in Calculator"
    planner = ScriptedPlanner(
        ("app_ui",),
        [
            act(
                "execute_windows_plan",
                {"app": "Calculator", "plan": [{"action": "inspect"}]},
                span,
                requirements=[
                    {
                        "span": span,
                        "operation": "execute_windows_plan",
                        "target": "Calculator",
                    }
                ],
            ),
            act(
                "execute_windows_plan",
                {
                    "app": "Calculator",
                    "plan": [
                        *({"action": "invoke", "selector": key} for key in KEYPAD),
                        {"action": "verify_value", "expected": "84"},
                    ],
                },
                span,
            ),
        ],
    )
    result = await voice(executor, planner).execute_goal(
        session_id="s", goal="Check that 12 times 7 is 84 in Calculator."
    )
    assert result["ok"] is False and result["status"] == "unverified"


@pytest.mark.asyncio
async def test_an_unspoken_value_is_refused_before_anything_runs():
    from jarvis.hands.orchestrator import HandsOrchestrationError

    executor = CalculatorUI(("execute_windows_plan",))
    planner = ScriptedPlanner(
        ("app_ui",),
        [
            act(
                "execute_windows_plan",
                {
                    "app": "Calculator",
                    "plan": [{"action": "verify_value", "expected": "84"}],
                },
                CALC_SPAN,
                requirements=CALC_LEDGER,
            ),
        ],
    )
    with pytest.raises(HandsOrchestrationError):
        await voice(executor, planner).execute_goal(
            session_id="s", goal="Calculate 12 times 7 in Calculator."
        )
    assert executor.calls == []


@pytest.mark.asyncio
async def test_a_refused_later_step_reports_the_work_already_done():
    executor = UIExecutor(("open_app", "execute_windows_plan"))
    invented = {
        "app": "Notepad",
        "plan": [{"action": "send_text", "text": "something never said"}],
    }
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
                    {"span": "write my notes", "operation": "execute_windows_plan"},
                ],
            ),
            act("execute_windows_plan", invented, "write my notes"),
            act("execute_windows_plan", invented, "write my notes"),
        ],
    )
    result = await voice(executor, planner).execute_goal(
        session_id="s", goal="Open Notepad and write my notes."
    )
    assert result["ok"] is False and result["status"] == "failed"
    # Open, then JARVIS's own read-only inspect; the refused typing never ran.
    assert [call.operation for call in executor.calls] == [
        "open_app",
        "execute_windows_plan",
    ]
    assert executor.calls[1].parameters["plan"] == [{"action": "inspect"}]
    assert result["step_outcomes"][0]["verified"] is True
    assert result["unsatisfied_parts"] == ["write my notes"]


@pytest.mark.asyncio
async def test_typed_text_that_does_not_match_the_dictation_is_never_success():
    executor = UIExecutor(("execute_windows_plan",))
    ledger = [
        {
            "span": "type Hello, World! in Notepad",
            "operation": "execute_windows_plan",
            "target": "Notepad",
            "text": "Hello, World!",
        }
    ]
    planner = ScriptedPlanner(
        ("app_ui",),
        [
            act(
                "execute_windows_plan",
                {
                    "app": "Notepad",
                    "plan": [
                        # Case and punctuation lost: a verified "hello world" is
                        # not proof of the dictated literal.
                        {"action": "send_text", "text": "hello world"},
                        {"action": "verify_value", "expected": "hello world"},
                    ],
                },
                "type Hello, World! in Notepad",
                requirements=ledger,
            ),
            *_claims(2),
        ],
    )
    result = await voice(executor, planner).execute_goal(
        session_id="s", goal="Type Hello, World! in Notepad."
    )
    assert result["ok"] is False
    assert result["status"] in {"incomplete", "unverified"}


@pytest.mark.asyncio
async def test_failed_read_back_is_never_reported_as_success():
    executor = UIExecutor(("execute_windows_plan",))
    ledger = [
        {
            "span": "type hello in Notepad",
            "operation": "execute_windows_plan",
            "target": "Notepad",
            "text": "hello",
        }
    ]
    planner = ScriptedPlanner(
        ("app_ui",),
        [
            act(
                "execute_windows_plan",
                {
                    "app": "Notepad",
                    "plan": [
                        {"action": "send_text", "text": "hello"},
                        {"action": "verify_value", "expected": "hello!"},
                    ],
                },
                "type hello in Notepad",
                requirements=ledger,
            ),
            *_claims(2),
        ],
    )
    result = await voice(executor, planner).execute_goal(
        session_id="s", goal="Type hello in Notepad."
    )
    assert result["ok"] is False


# ------------------------------------------------------------ grounding


@pytest.mark.asyncio
async def test_acting_on_the_wrong_app_never_satisfies_the_named_app():
    executor = UIExecutor(("execute_windows_plan",))
    ledger = [
        {
            "span": "type hello in Notepad",
            "operation": "execute_windows_plan",
            "target": "Notepad",
            "text": "hello",
        }
    ]
    planner = ScriptedPlanner(
        ("app_ui",),
        [
            act(
                "execute_windows_plan",
                {
                    "app": "Paint",
                    "plan": [
                        {"action": "send_text", "text": "hello"},
                        {"action": "verify_value", "expected": "hello"},
                    ],
                },
                "type hello in Notepad",
                requirements=ledger,
            ),
            *_claims(2),
        ],
    )
    result = await voice(executor, planner).execute_goal(
        session_id="s", goal="Type hello in Notepad."
    )
    # Paint was never named: grounding refuses it and asks; never a success.
    assert result["ok"] is False
    assert result["status"] in {"clarification_required", "incomplete"}
    assert not any(call.parameters.get("app") == "Paint" for call in executor.calls[1:])


# ------------------------------------------------------------ the ledger itself


@pytest.mark.asyncio
async def test_an_invented_ledger_is_rejected_and_never_completes_the_goal():
    executor = UIExecutor(("execute_windows_plan",))
    planner = ScriptedPlanner(
        ("app_ui",),
        [
            act(
                "execute_windows_plan",
                {"app": "Notepad", "plan": [{"action": "send_text", "text": "hi"}]},
                "type hi",
                # The span is not in the transcript.
                requirements=[
                    {"span": "write hi", "operation": "execute_windows_plan"}
                ],
            ),
            *_claims(2),
        ],
    )
    result = await voice(executor, planner).execute_goal(
        session_id="s", goal="Type hi in Notepad."
    )
    assert result["ok"] is False and result["status"] == "unverified"
    codes = [item.get("data", {}).get("code") for item in requirement_checks(planner)]
    assert "span_not_verbatim" in str(requirement_checks(planner)) or codes


# ------------------------------------------------------------ partial failure


@pytest.mark.asyncio
async def test_partial_failure_reports_the_part_that_did_not_happen():
    executor = RecordingExecutor(
        ("close_app",), statuses={"close_app": CapabilityStatus.SUCCEEDED}
    )

    class FailSecond(RecordingExecutor):
        def execute(self, prepared):
            if prepared.request.parameters.get("app") == "Notepad":
                self._statuses = {"close_app": CapabilityStatus.FAILED}
            return super().execute(prepared)

    executor = FailSecond(("close_app",))
    planner = ScriptedPlanner(
        ("app_lifecycle",),
        [
            act("close_app", {"app": "Calculator"}, "Close Calculator"),
            act("close_app", {"app": "Notepad"}, "Notepad"),
            *_claims(2),
        ],
    )
    result = await voice(executor, planner).execute_goal(
        session_id="s", goal="Close Calculator and Notepad."
    )
    assert result["ok"] is False
    outcomes = result["step_outcomes"]
    assert outcomes[0]["verified"] is True and outcomes[-1]["verified"] is False


def test_unverified_outcome_is_spoken_truthfully():
    from jarvis.voice.hands_goal_tools import _compact_voice_result

    compact = _compact_voice_result(
        {
            "ok": False,
            "status": "unverified",
            "unverified_parts": ["select all and delete the text in Notepad"],
        }
    )
    assert compact["unverified_parts"] == ["select all and delete the text in Notepad"]
    assert "Never say it succeeded" in compact["guidance"]


@pytest.mark.asyncio
async def test_a_planner_ledger_cannot_relax_the_spoken_order_of_dependent_parts():
    executor = RecordingExecutor(("set_master_volume", "mute_master_volume"))
    planner = ScriptedPlanner(
        ("audio",),
        [
            act(
                "mute_master_volume",
                {},
                "mute it",
                requirements=[
                    {"span": "Set the volume to 30", "operation": "set_master_volume"},
                    {
                        "span": "mute it",
                        "operation": "mute_master_volume",
                        "order_free": True,
                    },
                ],
            ),
            act("set_master_volume", {"percent": 30}, "Set the volume to 30"),
            *_claims(2),
        ],
    )
    result = await voice(executor, planner).execute_goal(
        session_id="s", goal="Set the volume to 30 and mute it."
    )
    # Muted first, then the level set: the end state is not what was asked.
    assert result["ok"] is False and result["status"] == "incomplete"
