"""15 Dec 2026: provider-facing planner envelope vs internal typed contracts.

The Windows probe showed Gemini rejecting four production shortlists with HTTP
400 "too many states for serving" (and the earlier required-field change did
not help). The provider now sees one small, stable envelope; parameters and the
requirement ledger travel as bounded JSON text and are decoded strictly, then
validated by the SAME typed contracts as before. These tests pin:

1. the envelope's shape (flat, all fields required, independent of shortlist);
2. equivalence with the previous typed path on valid AND invalid turns;
3. every explicitly required rejection.
"""

from __future__ import annotations

import asyncio
import json

import pytest

from jarvis.hands.contracts import (
    HandsPlannerEnvelope,
    PlannerResponseError,
    build_action_response_model,
    decode_planner_envelope,
    materialize_planner_response,
)

G08 = ("open_app", "close_app", "execute_windows_plan")
WIDE = (
    "open_app",
    "close_app",
    "execute_windows_plan",
    "set_master_volume",
    "mute_master_volume",
    "set_clipboard_text",
    "focus_window",
    "list_directory",
)


def envelope(
    decision="action",
    operation=None,
    parameters=None,
    evidence=None,
    question=None,
    requirements=None,
    *,
    raw_parameters=None,
    raw_requirements=None,
):
    return HandsPlannerEnvelope.model_validate(
        {
            "decision": decision,
            "operation": operation,
            "parameters_json": raw_parameters
            if raw_parameters is not None
            else (json.dumps(parameters) if parameters is not None else None),
            "evidence": evidence,
            "clarification_question": question,
            "goal_requirements_json": raw_requirements
            if raw_requirements is not None
            else (json.dumps(requirements) if requirements is not None else None),
        }
    )


def old_path(names, payload):
    """The previous provider path: typed schema straight from provider JSON."""

    typed = build_action_response_model(names).model_validate_json(json.dumps(payload))
    return materialize_planner_response(typed)


# ---------------------------------------------------------------- 1. shape


def test_envelope_is_flat_small_and_fully_required():
    schema = HandsPlannerEnvelope.model_json_schema()
    assert "$defs" not in schema
    assert set(schema["required"]) == set(schema["properties"])
    assert len(schema["properties"]) == 6
    for name, prop in schema["properties"].items():
        types = {prop.get("type")} | {b.get("type") for b in prop.get("anyOf", ())}
        assert types - {None} <= {"string", "null"}, name
        assert "items" not in json.dumps(prop), name  # no arrays at all


def test_planner_sends_the_same_envelope_for_every_shortlist():
    from jarvis.hands.planner import HandsSemanticPlanner
    from jarvis.hands.registry import HandsCapabilityRegistry

    registry = {op.operation: op for op in HandsCapabilityRegistry.default().operations}
    seen = []

    class Client:
        async def parse(self, *, system_prompt, input_payload, response_model):
            seen.append((response_model, input_payload))
            return envelope("complete")

    planner = HandsSemanticPlanner(Client())
    for names in (G08, WIDE, tuple(registry)[:40]):
        asyncio.run(
            planner.next_action(
                goal="Open Notepad.",
                recent_user_turns=("Open Notepad.",),
                candidate_operations=tuple(registry[n] for n in names if n in registry),
                observations=(),
            )
        )
    assert {model for model, _ in seen} == {HandsPlannerEnvelope}
    # The operation catalogue and parameter descriptions still reach the planner.
    catalog = seen[0][1]["candidate_operations"]
    assert [item["operation"] for item in catalog] == list(G08)
    assert all("parameter_schema" in item and item["description"] for item in catalog)


# ---------------------------------------------------------- 2. equivalence

VALID = [
    (
        G08,
        {
            "goal_requirements": [
                {"span": "Open Notepad", "operation": "open_app", "target": "Notepad"},
                {
                    "span": "type hello world",
                    "operation": "execute_windows_plan",
                    "kind": "change",
                    "text": "hello world",
                    "order_free": False,
                },
            ],
            "actions": [
                {
                    "operation": "open_app",
                    "parameters": {"app": "Notepad"},
                    "evidence": "Open Notepad",
                }
            ],
            "goal_complete": False,
            "clarification_question": None,
        },
    ),
    (
        G08,
        {
            "goal_requirements": [],
            "actions": [
                {
                    "operation": "execute_windows_plan",
                    "parameters": {
                        "app": "Notepad",
                        "plan": [
                            {"action": "focus", "selector": "Editor"},
                            {"action": "send_text", "text": "Hello, World!"},
                            {
                                "action": "verify_value",
                                "selector": "Editor",
                                "expected": "Hello, World!",
                            },
                            {"action": "press_keys", "keys": "ctrl+a"},
                            {"action": "invoke", "selector": "Btn"},
                            {"action": "inspect"},
                        ],
                    },
                    "evidence": "type Hello, World!",
                }
            ],
            "goal_complete": False,
            "clarification_question": None,
        },
    ),
    (
        WIDE,
        {
            "goal_requirements": [],
            "actions": [
                {
                    "operation": "set_master_volume",
                    "parameters": {"percent": "30"},  # lax coercion, same both ways
                    "evidence": "volume to 30",
                }
            ],
            "goal_complete": False,
            "clarification_question": None,
        },
    ),
    (
        WIDE,
        {
            "goal_requirements": [],
            "actions": [
                {
                    "operation": "mute_master_volume",
                    "parameters": {},
                    "evidence": "mute",
                }
            ],
            "goal_complete": False,
            "clarification_question": None,
        },
    ),
    (
        WIDE,
        {
            "goal_requirements": [
                {"span": "Close Notepad", "operation": "close_app", "target": "Notepad"}
            ],
            "actions": [],
            "goal_complete": True,
            "clarification_question": None,
        },
    ),
    (
        WIDE,
        {
            "goal_requirements": [],
            "actions": [],
            "goal_complete": False,
            "clarification_question": "Which window?",
        },
    ),
]


def as_envelope(payload):
    if payload["clarification_question"]:
        return envelope("clarification", question=payload["clarification_question"])
    reqs = payload["goal_requirements"] or None
    if payload["goal_complete"] and not payload["actions"]:
        return envelope("complete", requirements=reqs)
    (action,) = payload["actions"]
    return envelope(
        "action",
        action["operation"],
        action["parameters"],
        action["evidence"],
        requirements=reqs,
    )


@pytest.mark.parametrize(("names", "payload"), VALID)
def test_envelope_decodes_to_exactly_what_the_typed_path_produced(names, payload):
    assert decode_planner_envelope(as_envelope(payload), names) == old_path(
        names, payload
    )


INVALID_ACTIONS = [
    ("open_app", {"app": "Notepad", "extra": 1}),  # unexpected parameter
    ("open_app", {}),  # missing required parameter
    ("open_app", {"app": ["Notepad"]}),  # wrong type
    ("set_master_volume", {"percent": "loud"}),  # wrong type
    ("execute_windows_plan", {"app": "N", "plan": [{"action": "drag_drop"}]}),
    ("execute_windows_plan", {"app": "N", "plan": [{"action": "invoke"}]}),
    (
        "execute_windows_plan",
        {"app": "N", "plan": [{"action": "send_text", "text": "x", "x": 1}]},
    ),
]


@pytest.mark.parametrize(("operation", "parameters"), INVALID_ACTIONS)
def test_invalid_parameters_are_rejected_by_both_paths(operation, parameters):
    from pydantic import ValidationError

    payload = {
        "goal_requirements": [],
        "actions": [
            {"operation": operation, "parameters": parameters, "evidence": "e"}
        ],
        "goal_complete": False,
        "clarification_question": None,
    }
    with pytest.raises((ValidationError, PlannerResponseError)):
        old_path(WIDE, payload)
    with pytest.raises(PlannerResponseError) as caught:
        decode_planner_envelope(envelope("action", operation, parameters, "e"), WIDE)
    assert caught.value.code == "invalid_action"


# ----------------------------------------------------- 3. explicit rejections

DEEP = '{"app": "N", "x": ' + "[" * 9 + "]" * 9 + "}"
REJECTIONS = {
    "unknown operation": (
        lambda: envelope("action", "delete_everything", {}, "e"),
        "unknown_operation",
    ),
    "catalogued but not offered (unavailable)": (
        lambda: envelope("action", "set_master_volume", {"percent": 1}, "e"),
        "unknown_operation",
    ),
    "malformed parameters": (
        lambda: envelope(
            "action", "open_app", raw_parameters='{"app": "N"', evidence="e"
        ),
        "parameters_json_malformed",
    ),
    "duplicate key": (
        lambda: envelope(
            "action",
            "open_app",
            raw_parameters='{"app": "N", "app": "M"}',
            evidence="e",
        ),
        "parameters_json_duplicate_key",
    ),
    "nested duplicate key": (
        lambda: envelope(
            "action",
            "execute_windows_plan",
            raw_parameters='{"app": "N", "plan": [{"action": "inspect", "action": "x"}]}',
            evidence="e",
        ),
        "parameters_json_duplicate_key",
    ),
    "parameters not an object": (
        lambda: envelope("action", "open_app", raw_parameters='["N"]', evidence="e"),
        "parameters_json_wrong_type",
    ),
    "non-standard constant": (
        lambda: envelope(
            "action", "open_app", raw_parameters='{"app": NaN}', evidence="e"
        ),
        "parameters_json_malformed",
    ),
    "excessive nesting": (
        lambda: envelope("action", "open_app", raw_parameters=DEEP, evidence="e"),
        "parameters_json_too_deep",
    ),
    "missing evidence": (
        lambda: envelope("action", "open_app", {"app": "N"}, None),
        "invalid_action",
    ),
    "action without operation": (
        lambda: envelope("action", None, None, "e"),
        "contradictory_decision",
    ),
    "action plus question": (
        lambda: envelope("action", "open_app", {"app": "N"}, "e", "Which?"),
        "contradictory_decision",
    ),
    "completion plus action": (
        lambda: envelope("complete", "open_app", {"app": "N"}, "e"),
        "contradictory_decision",
    ),
    "completion plus question": (
        lambda: envelope("complete", question="Which?"),
        "contradictory_decision",
    ),
    "clarification without question": (
        lambda: envelope("clarification"),
        "contradictory_decision",
    ),
    "clarification plus action": (
        lambda: envelope("clarification", "open_app", {"app": "N"}, "e", "Which?"),
        "contradictory_decision",
    ),
    "ledger not an array": (
        lambda: envelope("complete", raw_requirements='{"span": "x"}'),
        "goal_requirements_json_wrong_type",
    ),
    "ledger malformed": (
        lambda: envelope("complete", raw_requirements="[{]"),
        "goal_requirements_json_malformed",
    ),
    "ledger unknown operation": (
        lambda: envelope(
            "complete", requirements=[{"span": "x", "operation": "teleport"}]
        ),
        "invalid_requirements",
    ),
    "ledger unexpected key": (
        lambda: envelope(
            "complete", requirements=[{"span": "x", "operation": "open_app", "why": 1}]
        ),
        "invalid_requirements",
    ),
    "ledger missing span": (
        lambda: envelope("complete", requirements=[{"operation": "open_app"}]),
        "invalid_requirements",
    ),
    "ledger too long": (
        lambda: envelope(
            "complete",
            requirements=[{"span": f"p{i}", "operation": "open_app"} for i in range(9)],
        ),
        "goal_requirements_json_too_many",
    ),
    "ledger duplicate key": (
        lambda: envelope(
            "complete",
            raw_requirements='[{"span": "a", "operation": "open_app", "span": "b"}]',
        ),
        "goal_requirements_json_duplicate_key",
    ),
}


@pytest.mark.parametrize("case", list(REJECTIONS), ids=list(REJECTIONS))
def test_explicit_rejections(case):
    build, code = REJECTIONS[case]
    with pytest.raises(PlannerResponseError) as caught:
        decode_planner_envelope(build(), G08)
    assert caught.value.code == code


def test_oversized_payloads_never_reach_decoding():
    from pydantic import ValidationError

    from jarvis.hands.contracts import MAX_PARAMETERS_JSON_CHARS, strict_json

    big = json.dumps({"app": "x" * MAX_PARAMETERS_JSON_CHARS})
    with pytest.raises(ValidationError):  # the envelope itself bounds the text
        envelope("action", "open_app", raw_parameters=big, evidence="e")
    with pytest.raises(PlannerResponseError) as caught:
        strict_json(
            big,
            field="parameters_json",
            max_chars=MAX_PARAMETERS_JSON_CHARS,
            expect=dict,
        )
    assert caught.value.code == "parameters_json_too_large"


def test_envelope_rejects_unknown_fields_and_bad_decisions():
    from pydantic import ValidationError

    base = envelope("complete").model_dump()
    with pytest.raises(ValidationError):
        HandsPlannerEnvelope.model_validate({**base, "actions": []})
    with pytest.raises(ValidationError):
        HandsPlannerEnvelope.model_validate({**base, "decision": "both"})
    with pytest.raises(ValidationError):
        HandsPlannerEnvelope.model_validate(
            {k: v for k, v in base.items() if k != "evidence"}
        )


# ------------------------------------------------------------ the probe tool


def _probe_modules():
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools" / "windows"))
    import paid_planner_benchmark as paid
    import planner_schema_probe as probe

    return paid, probe


def test_targeted_probe_covers_exactly_the_four_rejected_shortlists():
    _, probe = _probe_modules()
    targeted = probe.build_requests()
    assert [r["label"].split("(")[0] for r in targeted] == [
        "g08",
        "group:media",
        "group:app_ui",
        "largest-5-group-union",
    ]
    assert {r["model"] for r in targeted} == {HandsPlannerEnvelope}
    assert targeted[0]["operations"] == G08
    full = probe.build_requests(all_routes=True)
    assert len(full) == 21 and {r["model"] for r in full} == {HandsPlannerEnvelope}


def test_probe_needs_approval_and_reports_acceptance_and_local_decode(
    tmp_path, monkeypatch
):
    import httpx
    from google.genai._gaos.lib.compat_errors import APIError

    from jarvis.hands.provider_adapters import StructuredOutputTelemetry

    paid, probe = _probe_modules()
    seen = []
    body = {
        "error": {
            "code": 400,
            "message": "The specified schema produces a constraint that has too "
            "many states for serving.",
            "status": "INVALID_ARGUMENT",
        }
    }
    request = httpx.Request("POST", "https://example.invalid/v1beta/interactions")

    class Adapter:
        plan_thinking_level = None

        async def parse_with_telemetry(
            self, *, system_prompt, input_payload, response_model
        ):
            seen.append(len(input_payload["candidate_operations"]))
            if len(seen) == 4:  # simulate one remaining rejection
                raise APIError.generate(
                    400, body, None, httpx.Response(400, json=body, request=request)
                )
            parsed = envelope("action", "open_app", {"app": "Notepad"}, "Open Notepad")
            return StructuredOutputTelemetry(
                parsed=parsed, usage={}, usage_observed=False, latency_ms=1.0
            )

        async def aclose(self):
            return None

    monkeypatch.setattr(paid, "build_paid_adapter", lambda *a, **k: Adapter())
    monkeypatch.setenv(paid.PAID_REF, "paid-private-canary")
    assert probe.main(["--out-dir", str(tmp_path), "--interval", "0"]) == 3
    assert seen == []  # nothing sent without an approved maximum
    code = probe.main(["--out-dir", str(tmp_path), "--interval", "0", "--max-usd", "1"])
    assert code == 5 and len(seen) == 4
    report = next(tmp_path.glob("planner-schema-probe-*.md")).read_text()
    assert report.count("| accepted | action:open_app |") == 3
    assert "rejected_http_400 | - | 400 | INVALID_ARGUMENT" in report
    assert "paid-private-canary" not in report


def test_null_requirement_members_mean_not_stated():
    turn = decode_planner_envelope(
        envelope(
            "complete",
            requirements=[
                {
                    "span": "Open Notepad",
                    "operation": "open_app",
                    "kind": None,
                    "target": "Notepad",
                    "text": None,
                    "keys": None,
                    "order_free": None,
                }
            ],
        ),
        G08,
    )
    assert turn.requirements == (
        {
            "span": "Open Notepad",
            "operation": "open_app",
            "kind": "change",
            "target": "Notepad",
            "order_free": False,
        },
    )
    for missing in ("span", "operation"):
        item = {"span": "Open Notepad", "operation": "open_app", missing: None}
        with pytest.raises(PlannerResponseError) as caught:
            decode_planner_envelope(envelope("complete", requirements=[item]), G08)
        assert caught.value.code == "invalid_requirements"
