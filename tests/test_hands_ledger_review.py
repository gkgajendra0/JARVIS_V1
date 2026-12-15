"""Adversarial regressions from the 14 Dec independent review of c05cc11c.

1. Clause coverage is positional, never by shared words.
2. A verification proves an effect only when it reads the control that effect
   changed (or, for a literal typed into an unknown control, the literal).
3. Explicit sequencing is kept even across different applications.
"""

from __future__ import annotations

from types import SimpleNamespace as NS

import pytest
from tests.test_hands_semantic_completion import Resolver

from jarvis.voice.goal_completion import (
    ExecutedStep,
    LedgerError,
    assess,
    build_ledger,
    transcript_ledger,
)

OPS = frozenset({"open_app", "close_app", "execute_windows_plan"})


def ran(operation, parameters, *, records=None, verified=None):
    data = {}
    if records is not None:
        data["steps"] = records
    if verified is not None:
        data["verification_passed"] = verified
    return ExecutedStep(
        NS(operation=operation, parameters=parameters, entity_trace=()),
        NS(ok=True, data=data),
    )


def plan_run(app, plan, verify_passed=True):
    records = [
        {"index": i, "action": step["action"]}
        | ({"verified": verify_passed} if step["action"] == "verify_value" else {})
        for i, step in enumerate(plan, start=1)
    ]
    return ran("execute_windows_plan", {"app": app, "plan": plan}, records=records)


def ledger(goal, raw, resolver=None):
    return build_ledger(goal, raw, candidate_operations=OPS, resolver=resolver)


# ----------------------------------------------------- 1. positional coverage


@pytest.mark.parametrize(
    ("goal", "raw"),
    [
        (
            "Open Notepad and type hello in Notepad.",
            [{"span": "Open Notepad", "operation": "open_app", "target": "Notepad"}],
        ),
        (
            "Close Paint and open the Paint settings.",
            [{"span": "Close Paint", "operation": "close_app", "target": "Paint"}],
        ),
        (
            "Type hello in Notepad and save the hello file.",
            [
                {
                    "span": "Type hello in Notepad",
                    "operation": "execute_windows_plan",
                    "text": "hello",
                }
            ],
        ),
    ],
)
def test_an_omitted_part_sharing_words_with_another_is_uncovered(goal, raw):
    with pytest.raises(LedgerError) as error:
        ledger(goal, raw)
    assert error.value.code == "uncovered_part"


def test_the_omitted_part_cannot_produce_success():
    goal = "Open Notepad and type hello in Notepad."
    with pytest.raises(LedgerError):
        ledger(
            goal,
            [{"span": "Open Notepad", "operation": "open_app", "target": "Notepad"}],
        )
    # With no accepted ledger, nothing completes (the orchestrator reports
    # "unverified" after one requirement_check).
    assert (
        assess(None, [ran("open_app", {"app": "Notepad"}, verified=True)]).complete
        is False
    )


@pytest.mark.parametrize(
    ("goal", "raw"),
    [
        (
            "Please open Notepad, and then type salt and pepper.",
            [
                {"span": "open Notepad", "operation": "open_app", "target": "Notepad"},
                {
                    "span": "type salt and pepper",
                    "operation": "execute_windows_plan",
                    "text": "salt and pepper",
                },
            ],
        ),
        (
            "Select all and delete the text in Notepad.",
            [
                {
                    "span": "Select all and delete the text in Notepad",
                    "operation": "execute_windows_plan",
                    "target": "Notepad",
                }
            ],
        ),
        (
            "नोटपैड खोलो और hello लिखो।",
            [
                {"span": "नोटपैड खोलो", "operation": "open_app", "target": "नोटपैड"},
                {
                    "span": "hello लिखो",
                    "operation": "execute_windows_plan",
                    "text": "hello",
                },
            ],
        ),
    ],
)
def test_legitimate_spans_still_cover_their_clauses(goal, raw):
    assert len(ledger(goal, raw, Resolver())) == len(raw)


# ---------------------------------------------------- 2. bound verification

TAB = [
    {
        "span": "Add a new tab in Notepad",
        "operation": "execute_windows_plan",
        "target": "Notepad",
    }
]
TYPE = [
    {
        "span": "Type hello in Notepad",
        "operation": "execute_windows_plan",
        "target": "Notepad",
        "text": "hello",
    }
]


def test_verifying_an_unrelated_selector_never_proves_the_effect():
    run = plan_run(
        "Notepad",
        [
            {"action": "invoke", "selector": "AddTabButton"},
            {"action": "verify_value", "selector": "TitleBar", "expected": "Notepad"},
        ],
    )
    result = assess(ledger("Add a new tab in Notepad.", TAB), [run])
    assert result.complete and not result.verified
    assert result.unverified_parts == ("Add a new tab in Notepad",)


def test_naming_the_target_on_the_same_control_proves_nothing():
    run = plan_run(
        "Notepad",
        [
            {"action": "invoke", "selector": "AddTabButton"},
            {
                "action": "verify_value",
                "selector": "AddTabButton",
                "expected": "Notepad",
            },
        ],
    )
    assert not assess(ledger("Add a new tab in Notepad.", TAB), [run]).verified


def test_typed_literal_verified_in_another_control_is_not_proof():
    run = plan_run(
        "Notepad",
        [
            {"action": "send_text", "selector": "Editor", "text": "hello"},
            {"action": "verify_value", "selector": "SearchBox", "expected": "hello"},
        ],
    )
    result = assess(ledger("Type hello in Notepad.", TYPE), [run])
    assert result.complete and not result.verified


def test_focused_control_carries_to_untargeted_typing():
    wrong = plan_run(
        "Notepad",
        [
            {"action": "focus", "selector": "Editor"},
            {"action": "send_text", "text": "hello"},
            {"action": "verify_value", "selector": "SearchBox", "expected": "hello"},
        ],
    )
    right = plan_run(
        "Notepad",
        [
            {"action": "focus", "selector": "Editor"},
            {"action": "send_text", "text": "hello"},
            {"action": "verify_value", "selector": "Editor", "expected": "hello"},
        ],
    )
    req = ledger("Type hello in Notepad.", TYPE)
    assert not assess(req, [wrong]).verified
    assert assess(req, [right]).verified


def test_same_control_with_the_literal_is_proof():
    run = plan_run(
        "Notepad",
        [
            {"action": "send_text", "selector": "Editor", "text": "hello"},
            {"action": "verify_value", "selector": "Editor", "expected": "hello"},
        ],
    )
    assert assess(ledger("Type hello in Notepad.", TYPE), [run]).verified


def test_literal_into_an_unknown_control_is_proven_by_its_literal():
    run = plan_run(
        "Notepad",
        [
            {"action": "send_text", "text": "hello"},
            {"action": "verify_value", "selector": "Editor", "expected": "hello"},
        ],
    )
    assert assess(ledger("Type hello in Notepad.", TYPE), [run]).verified


def test_a_ui_effect_is_proven_by_its_own_control_and_a_spoken_value():
    goal = "Turn on word wrap in Notepad."
    req = ledger(
        goal,
        [
            {
                "span": "Turn on word wrap in Notepad",
                "operation": "execute_windows_plan",
                "target": "Notepad",
            }
        ],
    )
    run = plan_run(
        "Notepad",
        [
            {"action": "invoke", "selector": "WordWrap"},
            {"action": "verify_value", "selector": "WordWrap", "expected": "on"},
        ],
    )
    assert assess(req, [run]).verified


def test_a_failed_bound_verification_is_not_proof():
    run = plan_run(
        "Notepad",
        [
            {"action": "send_text", "selector": "Editor", "text": "hello"},
            {"action": "verify_value", "selector": "Editor", "expected": "hello"},
        ],
        verify_passed=False,
    )
    assert not assess(ledger("Type hello in Notepad.", TYPE), [run]).verified


# ------------------------------------------------------ 3. explicit sequencing


def _reversed(goal):
    req = transcript_ledger(goal)
    assert req is not None and len(req) == 2
    first = [ran(r.operation, {"app": r.target}, verified=True) for r in req]
    return req, assess(req, first), assess(req, list(reversed(first)))


@pytest.mark.parametrize(
    "goal",
    [
        "Close Notepad, then open Paint.",
        "Close Notepad and then open Paint.",
        "Notepad band karo aur phir Paint kholo.",
        "Notepad band karo phir Paint kholo.",
        "Close Notepad before open Paint.",
        "Open Notepad, after that open Calculator.",
    ],
)
def test_explicit_sequencing_is_kept_across_different_apps(goal):
    req, spoken, reverse = _reversed(goal)
    assert not any(r.order_free for r in req)
    assert spoken.complete and spoken.verified
    assert not reverse.complete


@pytest.mark.parametrize(
    "goal", ["Open Calculator and Notepad.", "Close Notepad and Calculator."]
)
def test_unsequenced_independent_apps_stay_order_free(goal):
    req, spoken, reverse = _reversed(goal)
    assert all(r.order_free for r in req)
    assert spoken.verified and reverse.verified


@pytest.mark.parametrize(
    "goal", ["Open Notepad or Calculator.", "Open Paint after close Notepad."]
)
def test_alternatives_and_inverted_order_are_never_derived_deterministically(goal):
    # "or" asks for one of them; "X after Y" means Y first. Neither may become a
    # spoken-order ledger demanding both / the wrong order.
    assert transcript_ledger(goal) is None


# ---------------- 15 Dec physical run: fuzzy app mention invented a requirement


class _Catalog:
    def __init__(self, names):
        from jarvis.hands.app_catalog import InstalledApp

        self._entries = tuple(
            InstalledApp(name, "app." + name.casefold().replace(" ", "."))
            for name in names
        )

    def entries(self):
        return self._entries

    def resolve(self, query):
        from jarvis.hands.app_catalog import AppCatalogError

        raise AppCatalogError(query)


def _real_resolver(*names):
    from jarvis.hands.entities import AppEntityResolver

    return AppEntityResolver(_Catalog(names))


PHYSICAL = "Open Notepad and then type Hello World."
PLANNER_LEDGER = [
    {"span": "Open Notepad", "operation": "open_app", "target": "Notepad"},
    {
        "span": "type Hello World",
        "operation": "execute_windows_plan",
        "text": "Hello World",
    },
]


def test_fuzzy_app_mentions_never_turn_typing_into_an_app_to_open():
    # The production resolver fuzzily "mentions" Word (world) and Hello in
    # "type hello world"; before the fix this produced
    # [open_app notepad, open_app "type hello world"].
    resolver = _real_resolver("Notepad", "Word", "Hello", "Calculator")
    assert transcript_ledger(PHYSICAL, resolver) is None


def test_the_physical_command_ledger_is_accepted_with_the_real_resolver():
    resolver = _real_resolver("Notepad", "Word", "Hello", "Calculator")
    ledger = build_ledger(
        PHYSICAL, PLANNER_LEDGER, candidate_operations=OPS, resolver=resolver
    )
    assert [(r.operation, r.text) for r in ledger] == [
        ("open_app", None),
        ("execute_windows_plan", "Hello World"),
    ]


def test_bare_app_coordination_still_derives_with_the_real_resolver():
    resolver = _real_resolver("Notepad", "Word", "Calculator")
    for goal, apps in [
        ("Close Calculator and Notepad.", ["calculator", "notepad"]),
        ("Open Notepad and Word.", ["notepad", "word"]),
    ]:
        ledger = transcript_ledger(goal, resolver)
        assert [r.target for r in ledger] == apps


def test_exact_literal_validation_is_unchanged_for_the_physical_command():
    resolver = _real_resolver("Notepad", "Word", "Hello")
    for wrong in ("hello world", "Hello world", "Hello World!", "HelloWorld"):
        raw = [PLANNER_LEDGER[0], {**PLANNER_LEDGER[1], "text": wrong}]
        with pytest.raises(LedgerError) as caught:
            build_ledger(PHYSICAL, raw, candidate_operations=OPS, resolver=resolver)
        assert caught.value.code == "text_not_verbatim"
