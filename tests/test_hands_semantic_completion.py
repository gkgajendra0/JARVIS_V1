"""Regression tests for ordered semantic completion, without desktop execution."""

from types import SimpleNamespace

import pytest

from jarvis.voice.goal_completion import ExecutedStep, assess


def step(operation, parameters, evidence, *, verified=True, records=None):
    data = {"verification_passed": verified}
    if records is not None:
        data["steps"] = records
    return ExecutedStep(
        SimpleNamespace(operation=operation, parameters=parameters, entity_trace=()),
        SimpleNamespace(ok=True, data=data),
        evidence,
    )


def test_open_app_is_not_evidence_of_typing_even_with_full_quote():
    goal = "Open Notepad and type hello world in Notepad."
    opened = step("open_app", {"app": "notepad"}, goal)
    result = assess(goal, [opened])
    assert not result.complete
    assert result.unsatisfied_parts == ("type hello world in notepad",)


@pytest.mark.parametrize("kind", ["focus", "inspect", "click", "send_text"])
def test_unrelated_ui_effect_does_not_prove_typing(kind):
    action = {"action": kind, "selector": "editor", "text": "hello"}
    typed = step(
        "execute_windows_plan",
        {"app": "notepad", "plan": [action]},
        "type hello world in Notepad",
    )
    assert not assess("Type hello world in Notepad.", [typed]).complete


def test_ordered_native_requirements_cannot_be_reversed():
    goal = "Set volume to 30 and mute it."
    volume = step("set_master_volume", {"percent": 30}, "Set volume to 30")
    mute = step("mute_master_volume", {}, "mute it")
    assert assess(goal, [volume, mute]).complete
    assert not assess(goal, [mute, volume]).complete


def test_ordered_typing_must_follow_open():
    goal = "Open Notepad and type hello world."
    opened = step("open_app", {"app": "notepad"}, "Open Notepad")
    typed = step(
        "execute_windows_plan",
        {"app": "notepad", "plan": [{"action": "send_text", "text": "hello world"}]},
        "type hello world",
    )
    assert assess(goal, [opened, typed]).complete
    assert not assess(goal, [typed, opened]).complete


def test_ui_effects_in_one_plan_are_distinct_and_ordered():
    goal = "Select all the text and delete it."
    edit = {"action": "press_keys", "keys": "ctrl+a delete"}
    reverse = {"action": "press_keys", "keys": "delete ctrl+a"}

    def execute(action):
        return step(
            "execute_windows_plan",
            {"app": "notepad", "plan": [action]},
            goal,
        )

    assert assess(goal, [execute(edit)]).complete
    assert not assess(goal, [execute(reverse)]).complete


def test_structured_text_verification_must_check_the_requested_value():
    goal = "Type hello world."
    plan = [
        {"action": "send_text", "text": "hello world", "selector": "editor"},
        {
            "action": "verify_value",
            "expected": "unrelated",
            "selector": "editor",
        },
    ]
    records = [
        {"index": 1, "action": "send_text"},
        {"index": 2, "action": "verify_value", "verified": True},
    ]

    def execute():
        return step(
            "execute_windows_plan",
            {"app": "notepad", "plan": plan},
            goal,
            records=records,
        )

    assert not assess(goal, [execute()]).complete
    plan[1]["expected"] = "hello world"
    assert assess(goal, [execute()]).complete
    assert not assess(
        goal,
        [
            step(
                "execute_windows_plan",
                {"app": "notepad", "plan": plan},
                goal,
                verified=False,
                records=records,
            )
        ],
    ).complete
