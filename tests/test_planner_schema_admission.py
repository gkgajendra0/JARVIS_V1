"""15 Dec 2026: g08 schema (HandsPlannerTurn_32122564dd) was rejected with HTTP 400.

Gemini documents that a structured-output schema whose decoding automaton has
"too many states or too much branching" is rejected with 400 INVALID_ARGUMENT,
naming long runs of optional properties, nested array limits and many-way
anyOf. The requirement ledger added a list (8 items) of objects with five
consecutive OPTIONAL fields next to the UI-plan union. These tests pin the fix
(every requirement field required, null when not stated) for every shortlist the
router can produce. Provider acceptance itself is qualified on Windows with
``tools/windows/planner_schema_probe.py``.
"""

from __future__ import annotations

import itertools

import pytest

from jarvis.hands import orchestrator as hands_orchestrator
from jarvis.hands.contracts import build_action_response_model


def _shortlist(selected):
    names = {key: ops for key, _, ops in hands_orchestrator._ROUTE_GROUP_SPECS}
    related = hands_orchestrator._SAFE_RELATED_GROUPS
    expanded = list(selected)
    for key in selected:
        for extra in related.get(key, ()):
            if extra not in expanded:
                expanded.append(extra)
    out: list[str] = []
    for key in expanded:
        for operation in names[key]:
            if operation not in out:
                out.append(operation)
    return tuple(out)


def _requirement_def(schema):
    return next(
        v for k, v in schema["$defs"].items() if k.startswith("HandsRequirement_")
    )


def test_g08_schema_is_reconstructed_exactly():
    model = build_action_response_model(
        ("open_app", "close_app", "execute_windows_plan")
    )
    assert model.__name__ == "HandsPlannerTurn_32122564dd"


def test_requirement_fields_are_all_required_and_nullable_where_unstated():
    schema = build_action_response_model(
        ("open_app", "close_app", "execute_windows_plan")
    ).model_json_schema()
    requirement = _requirement_def(schema)
    assert set(requirement["required"]) == set(requirement["properties"])
    for name in ("target", "text", "keys"):
        types = {
            branch.get("type") for branch in requirement["properties"][name]["anyOf"]
        }
        assert types == {"string", "null"}


@pytest.mark.parametrize(
    "selected",
    [(key,) for key, _, _ in hands_orchestrator._ROUTE_GROUP_SPECS],
    ids=lambda keys: "+".join(keys),
)
def test_every_single_group_shortlist_has_no_optional_requirement_run(selected):
    schema = build_action_response_model(_shortlist(selected)).model_json_schema()
    requirement = _requirement_def(schema)
    assert set(requirement["required"]) == set(requirement["properties"])


def test_null_means_absent_in_the_materialized_ledger():
    from jarvis.hands.contracts import materialize_planner_response

    model = build_action_response_model(("open_app",))
    turn = materialize_planner_response(
        model.model_validate(
            {
                "goal_requirements": [
                    {
                        "span": "Open Notepad",
                        "operation": "open_app",
                        "kind": "change",
                        "target": "Notepad",
                        "text": None,
                        "keys": None,
                        "order_free": False,
                    }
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
            }
        )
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


def test_largest_five_group_union_still_builds():
    keys = [key for key, _, _ in hands_orchestrator._ROUTE_GROUP_SPECS]
    largest = max((_shortlist(sel) for sel in itertools.combinations(keys, 5)), key=len)
    schema = build_action_response_model(largest).model_json_schema()
    requirement = _requirement_def(schema)
    assert set(requirement["required"]) == set(requirement["properties"])


def test_schema_probe_records_provider_rejection_and_needs_approval(
    tmp_path, monkeypatch
):
    import sys
    from pathlib import Path

    import httpx
    from google.genai._gaos.lib.compat_errors import APIError

    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools" / "windows"))
    import paid_planner_benchmark as paid
    import planner_schema_probe as probe

    request = httpx.Request("POST", "https://example.invalid/v1beta/interactions")
    body = {
        "error": {
            "code": 400,
            "message": "The specified schema produces a constraint that has too "
            "many states for serving.",
            "status": "INVALID_ARGUMENT",
        }
    }
    seen = []

    class Adapter:
        plan_thinking_level = None

        async def parse_with_telemetry(
            self, *, system_prompt, input_payload, response_model
        ):
            seen.append(response_model.__name__)
            schema = response_model.model_json_schema()
            requirement = next(
                v
                for k, v in schema["$defs"].items()
                if k.startswith("HandsRequirement_")
            )
            if set(requirement["required"]) != set(requirement["properties"]):
                raise APIError.generate(
                    400, body, None, httpx.Response(400, json=body, request=request)
                )

        async def aclose(self):
            return None

    monkeypatch.setattr(paid, "build_paid_adapter", lambda *a, **k: Adapter())
    monkeypatch.setenv(paid.PAID_REF, "paid-private-canary")
    # Nothing is sent without an approved maximum.
    assert probe.main(["--out-dir", str(tmp_path), "--interval", "0"]) == 3
    assert seen == []
    assert (
        probe.main(["--out-dir", str(tmp_path), "--interval", "0", "--max-usd", "1"])
        == 0
    )
    report = next(tmp_path.glob("planner-schema-probe-*.md")).read_text()
    assert "g08-9570f317 (rejected 14 Dec) | HandsPlannerTurn_32122564dd" in report
    assert "rejected_http_400 | 400 | INVALID_ARGUMENT | The specified schema" in report
    assert report.count("| accepted |") == len(seen) - 1
    assert "paid-private-canary" not in report


def test_probe_counts_a_served_schema_as_accepted_even_with_odd_content():
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools" / "windows"))
    import planner_schema_probe as probe

    from jarvis.hands.provider_adapters import (
        StructuredOutputError,
        StructuredOutputTelemetry,
    )

    baseline = probe._FixedSchema("HandsPlannerTurn_x", {"type": "object"})
    parsed = baseline.model_validate_json('{"actions": []}')
    # The production telemetry type accepts it (no TypeError -> no false
    # "inconclusive" when the provider serves the old schema).
    StructuredOutputTelemetry(
        parsed=parsed, usage={}, usage_observed=False, latency_ms=1.0
    )
    assert probe.classify(None)["verdict"] == "accepted"
    assert probe.classify(StructuredOutputError("invalid"))["verdict"] == "accepted"
    assert probe.classify(TimeoutError())["verdict"] == "inconclusive"
