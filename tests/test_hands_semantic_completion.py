"""Requirement-ledger completion (14 Dec 2026 release audit).

Replaces the earlier evidence-word/regex approach. The planner declares WHAT was
asked (validated ledger); JARVIS proves each part from executed effects and the
executor's own step records. No desktop execution; fictional data.
"""

from __future__ import annotations

import typing
from types import SimpleNamespace

import pytest

from jarvis.voice.goal_completion import (
    ExecutedStep,
    LedgerError,
    assess,
    build_ledger,
    transcript_ledger,
)

UI = "execute_windows_plan"
OPS = frozenset(
    {
        UI,
        "open_app",
        "close_app",
        "set_master_volume",
        "mute_master_volume",
        "list_windows",
        "minimize_window",
        "set_clipboard_text",
    }
)


class Resolver:
    """Minimal installed-app mention finder (literal names only)."""

    APPS: typing.ClassVar[dict[str, str]] = {
        "notepad": "Notepad",
        "calculator": "Calculator",
        "paint": "Paint",
    }

    def _mentioned_apps(self, texts):
        found = []
        for text in texts:
            folded = str(text).casefold()
            for key, name in self.APPS.items():
                if key in folded:
                    found.append(
                        (
                            900,
                            SimpleNamespace(app_id=f"app.{key}", display_name=name),
                            text,
                        )
                    )
        return found


RESOLVER = Resolver()


def native(operation, parameters=None, *, verified=True, ok=True, app_id=None):
    trace = ({"app_id": app_id},) if app_id else ()
    data = {} if verified is None else {"verification_passed": verified}
    return ExecutedStep(
        SimpleNamespace(
            operation=operation, parameters=parameters or {}, entity_trace=trace
        ),
        SimpleNamespace(ok=ok, data=data),
    )


def ui_plan(plan, *, typed=None, records=True, app="Notepad"):
    """A structured plan with executor-style step records. ``typed`` is the
    control's value afterwards (drives verify_value like the real executor)."""

    out = []
    for index, step in enumerate(plan, start=1):
        record = {"index": index, "action": step["action"], "payload": {"exit_code": 0}}
        if step["action"] == "verify_value":
            record["verified"] = typed is not None and step["expected"] in typed
        out.append(record)
    data = {"steps": out} if records else {}
    return ExecutedStep(
        SimpleNamespace(
            operation=UI,
            parameters={"app": app, "plan": plan},
            entity_trace=({"app_id": f"app.{app.casefold()}"},),
        ),
        SimpleNamespace(ok=True, data=data),
    )


def ledger(goal, *requirements):
    return build_ledger(
        goal, list(requirements), candidate_operations=OPS, resolver=RESOLVER
    )


# ------------------------------------------------------------- the previous six


def test_open_app_is_not_evidence_of_typing():
    goal = "Open Notepad and type hello world in Notepad."
    req = ledger(
        goal,
        {"span": "Open Notepad", "operation": "open_app", "target": "Notepad"},
        {"span": "type hello world in Notepad", "operation": UI, "target": "Notepad",
         "text": "hello world"},
    )  # fmt: skip
    opened = native("open_app", {"app": "Notepad"}, app_id="app.notepad")
    result = assess(req, [opened])
    assert not result.complete
    assert result.unsatisfied_parts == ("type hello world in Notepad",)


@pytest.mark.parametrize(
    "plan",
    [
        [{"action": "focus", "selector": "editor"}],
        [{"action": "inspect"}],
        [{"action": "click", "selector": "editor"}],
        [{"action": "send_text", "text": "hello"}],
    ],
)
def test_unrelated_ui_effects_do_not_satisfy_a_typing_requirement(plan):
    goal = "Type hello world in Notepad."
    req = ledger(goal, {"span": goal[:-1], "operation": UI, "target": "Notepad",
                        "text": "hello world"})  # fmt: skip
    assert not assess(req, [ui_plan(plan, typed="hello")]).complete


def test_spoken_order_is_enforced_unless_the_part_is_order_free():
    goal = "Set volume to 30 and mute it."
    req = transcript_ledger(goal)
    volume = native("set_master_volume", {"percent": 30})
    mute = native("mute_master_volume")
    assert assess(req, [volume, mute]).verified
    # Muting first and then setting the level leaves the user's goal unmet.
    assert not assess(req, [mute, volume]).complete
    free = ledger(
        "Open Notepad and Calculator.",
        {"span": "Open Notepad", "operation": "open_app", "target": "Notepad"},
        {"span": "Calculator", "operation": "open_app", "target": "Calculator",
         "order_free": True},
    )  # fmt: skip
    calc = native("open_app", {"app": "Calculator"}, app_id="app.calculator")
    note = native("open_app", {"app": "Notepad"}, app_id="app.notepad")
    assert assess(free, [calc, note]).verified


def test_typing_must_follow_open_and_needs_value_verification():
    goal = "Open Notepad and type hello world."
    req = ledger(
        goal,
        {"span": "Open Notepad", "operation": "open_app", "target": "Notepad"},
        {"span": "type hello world", "operation": UI, "text": "hello world"},
    )
    opened = native("open_app", {"app": "Notepad"}, app_id="app.notepad")
    typed = ui_plan(
        [
            {"action": "send_text", "text": "hello world"},
            {"action": "verify_value", "expected": "hello world"},
        ],
        typed="hello world",
    )
    assert assess(req, [opened, typed]).verified
    assert not assess(req, [typed, opened]).complete


def test_chords_are_distinct_and_ordered():
    goal = "Select all the text in Notepad and delete it."
    req = ledger(
        goal,
        {"span": "Select all the text in Notepad", "operation": UI,
         "target": "Notepad", "keys": "ctrl+a"},
        {"span": "delete it", "operation": UI, "keys": "delete"},
    )  # fmt: skip
    forward = ui_plan([{"action": "press_keys", "keys": "ctrl+a delete"}])
    reverse = ui_plan([{"action": "press_keys", "keys": "delete ctrl+a"}])
    once = ui_plan([{"action": "press_keys", "keys": "ctrl+a"}])
    result = assess(req, [forward])
    assert result.complete and not result.verified  # keys: performed, unconfirmed
    assert not assess(req, [reverse]).complete
    assert not assess(req, [once]).complete


def test_only_a_verification_of_the_requested_literal_proves_typing():
    goal = "Type hello world in Notepad."
    req = ledger(goal, {"span": goal[:-1], "operation": UI, "target": "Notepad",
                        "text": "hello world"})  # fmt: skip
    unrelated = ui_plan(
        [
            {"action": "send_text", "text": "hello world"},
            {"action": "verify_value", "expected": "unrelated"},
        ],
        typed="hello world unrelated",
    )
    assert not assess(req, [unrelated]).verified
    matching = ui_plan(
        [
            {"action": "send_text", "text": "hello world"},
            {"action": "verify_value", "expected": "hello world"},
        ],
        typed="hello world",
    )
    assert assess(req, [matching]).verified
    failed_check = ui_plan(
        [
            {"action": "send_text", "text": "hello world"},
            {"action": "verify_value", "expected": "hello world"},
        ],
        typed="something else",
    )
    assert not assess(req, [failed_check]).verified


# ------------------------------------------------------- the audit's extra cases


def test_literal_text_is_exact_including_case_and_punctuation():
    goal = "Type Hello, World! in Notepad."
    req = ledger(goal, {"span": goal[:-1], "operation": UI, "target": "Notepad",
                        "text": "Hello, World!"})  # fmt: skip
    lower = ui_plan([{"action": "send_text", "text": "hello world"}])
    exact = ui_plan([{"action": "send_text", "text": "Hello, World!"}])
    assert not assess(req, [lower]).complete
    assert assess(req, [exact]).complete
    with pytest.raises(LedgerError) as caught:
        ledger(goal, {"span": goal[:-1], "operation": UI, "text": "hello, world!"})
    assert caught.value.code == "text_not_verbatim"


def test_conjunction_inside_dictated_text_is_one_literal():
    goal = "Type salt and pepper in Notepad."
    req = ledger(goal, {"span": goal[:-1], "operation": UI, "target": "Notepad",
                        "text": "salt and pepper"})  # fmt: skip
    typed = ui_plan([{"action": "send_text", "text": "salt and pepper"}])
    assert assess(req, [typed]).complete


def test_hindi_and_hinglish_spans_and_literals_are_verbatim():
    goal = "Notepad mein likho नमस्ते दुनिया"
    req = ledger(goal, {"span": goal, "operation": UI, "target": "Notepad",
                        "text": "नमस्ते दुनिया"})  # fmt: skip
    typed = ui_plan(
        [
            {"action": "send_text", "text": "नमस्ते दुनिया"},
            {"action": "verify_value", "expected": "नमस्ते दुनिया"},
        ],
        typed="नमस्ते दुनिया",
    )
    assert assess(req, [typed]).verified
    hinglish = transcript_ledger("Calculator aur Notepad band karo.", RESOLVER)
    assert [r.operation for r in hinglish] == ["close_app", "close_app"]


def test_mock_results_without_executor_step_records_prove_nothing():
    goal = "Type hello world in Notepad."
    req = ledger(goal, {"span": goal[:-1], "operation": UI, "target": "Notepad",
                        "text": "hello world"})  # fmt: skip
    bare = ui_plan([{"action": "send_text", "text": "hello world"}], records=False)
    assert not assess(req, [bare]).complete


def test_one_effect_never_satisfies_two_requirements():
    req = transcript_ledger("Close Calculator and Notepad.", RESOLVER)
    calc = native("close_app", {"app": "Calculator"}, app_id="app.calculator")
    result = assess(req, [calc])
    assert result.unsatisfied_parts == ("notepad",)
    assert result.unaddressed_targets == ("Notepad",)


def test_app_named_only_in_result_data_is_not_acted_on():
    req = transcript_ledger("Close Calculator and Notepad.", RESOLVER)
    calc = native("close_app", {"app": "Calculator"}, app_id="app.calculator")
    listing = ExecutedStep(
        SimpleNamespace(operation="list_windows", parameters={}, entity_trace=()),
        SimpleNamespace(
            ok=True, data={"windows": ["Notepad"], "verification_passed": True}
        ),
    )
    assert not assess(req, [calc, listing]).complete


def test_wrong_level_does_not_satisfy_the_spoken_level():
    req = transcript_ledger("Set volume to 30 and mute it.")
    assert not assess(
        req,
        [native("set_master_volume", {"percent": 40}), native("mute_master_volume")],
    ).complete


def test_missing_verification_is_never_treated_as_verified():
    req = transcript_ledger("Mute the volume.")
    unknown = native("mute_master_volume", verified=None)
    result = assess(req, [unknown])
    assert result.complete and not result.verified
    read = ledger("Which windows are open?", {"span": "Which windows are open",
                                              "operation": "list_windows", "kind": "read"})  # fmt: skip
    listing = native("list_windows", verified=None)
    assert not assess(read, [listing]).verified  # not classified read-only here
    listed = ExecutedStep(listing.action, listing.result, read_only=True)
    assert assess(read, [listed]).verified


def test_read_only_plan_answers_reads_but_never_a_change():
    goal = "Add a new tab in Notepad."
    change = ledger(goal, {"span": goal[:-1], "operation": UI, "target": "Notepad"})
    inspect_only = ui_plan([{"action": "inspect"}])
    assert not assess(change, [inspect_only]).complete
    invoked = ui_plan(
        [{"action": "inspect"}, {"action": "invoke", "selector": "tab-add"}]
    )
    result = assess(change, [invoked])
    assert result.complete and not result.verified  # performed, unconfirmed
    read = ledger("What does Notepad show?", {"span": "What does Notepad show",
                                             "operation": UI, "kind": "read",
                                             "target": "Notepad"})  # fmt: skip
    assert assess(read, [inspect_only]).verified


def test_no_ledger_never_completes():
    assert not assess(None, [native("open_app", {"app": "Notepad"})]).complete


# ------------------------------------------------------------- ledger validation


@pytest.mark.parametrize(
    ("goal", "requirements", "code"),
    [
        ("Open Notepad.", [{"span": "Open Paint", "operation": "open_app"}],
         "span_not_verbatim"),
        ("Set volume to 30 and mute it.",
         [{"span": "Set volume to 30", "operation": "set_master_volume"}],
         "uncovered_part"),
        ("Set volume to 30 and mute it.",
         [{"span": "Set volume to 30", "operation": "set_master_volume"},
          {"span": "mute it", "operation": "set_master_volume"}],
         "contradicts_transcript"),
        ("Close Calculator and Notepad.",
         [{"span": "Close Calculator", "operation": "close_app", "target": "Calculator"},
          {"span": "Notepad", "operation": "close_app", "target": "Calculator"}],
         "target_not_in_span"),
        ("Open Notepad.", [{"span": "Open Notepad", "operation": "format_disk"}],
         "unknown_operation"),
        ("In Notepad select all.",
         [{"span": "In Notepad select all", "operation": UI, "keys": "ctrl+s"}],
         "invalid_keys"),
        ("In Notepad press enter.",
         [{"span": "In Notepad press enter", "operation": UI, "keys": "ctrl+t"}],
         "keys_not_named"),
        ("Open Notepad and Paint.",
         [{"span": "Open Notepad and Paint", "operation": "open_app",
           "target": "Notepad and Paint"}],
         "ambiguous_target"),
    ],
)  # fmt: skip
def test_ledger_validation_rejects_unfounded_decompositions(goal, requirements, code):
    with pytest.raises(LedgerError) as caught:
        ledger(goal, *requirements)
    assert caught.value.code == code


def test_planner_ledger_inherits_the_spoken_level_from_the_grammar():
    req = ledger(
        "Set volume to 30 and mute it.",
        {"span": "Set volume to 30", "operation": "set_master_volume"},
        {"span": "mute it", "operation": "mute_master_volume"},
    )
    assert dict(req[0].parameters) == {"percent": 30.0}


# ------------------------------------------- owner run 23 Dec 2026 (volume)


def test_a_described_target_on_a_system_wide_action_is_satisfied():
    # "Now increase volume to 100%." The planner named "volume" as the target.
    # The step's only parameter is a number, so there is nothing to compare the
    # word with: the verified volume change fulfils the request.
    goal = "Now increase volume to 100%."
    req = ledger(
        goal,
        {"span": "increase volume to 100%", "operation": "set_master_volume",
         "target": "volume"},
    )  # fmt: skip
    result = assess(req, [native("set_master_volume", {"percent": 100})])
    assert result.complete and result.verified


def test_an_app_target_still_has_to_match_the_step():
    goal = "Open Notepad."
    req = ledger(
        goal, {"span": "Open Notepad", "operation": "open_app", "target": "Notepad"}
    )
    opened_other = native("open_app", {"app": "Paint"}, app_id="app.paint")
    assert not assess(req, [opened_other]).complete


def test_a_described_target_contradicted_by_a_named_parameter_is_not_satisfied():
    goal = "Minimize the editor window."
    req = ledger(
        goal,
        {"span": "Minimize the editor window", "operation": "minimize_window",
         "target": "editor"},
    )  # fmt: skip
    other = native("minimize_window", {"app": "Paint"})
    assert not assess(req, [other]).complete
