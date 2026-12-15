"""Paid planner benchmark: cost bound shown and approved before any send,
paid credential only, bounded spend, evidence-only recommendation. No network."""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import sys
import types
import typing
from pathlib import Path

import pytest

from jarvis.hands.contracts import HandsPlannerEnvelope
from jarvis.hands.planner import HandsRouteSelection

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools" / "windows"))
import paid_planner_benchmark as paid
import planner_diagnostic as diag

# The provider-facing plan schema is the stable envelope (15 Dec 2026).
PLAN_MODEL = HandsPlannerEnvelope
ROUTE = {
    "system_prompt": "R",
    "input_payload": {"g": 1},
    "response_model": HandsRouteSelection,
}
PLAN = {
    "system_prompt": "P",
    "input_payload": {
        "candidate_operations": [{"operation": "open_app"}, {"operation": "close_app"}]
    },
    "response_model": PLAN_MODEL,
}
TODAY = dt.date(2026, 12, 13)


async def fake_capture(goal):
    return ROUTE, PLAN, {"app_lifecycle_group": [2], "route_groups": 6}


class FakeAdapter:
    created: typing.ClassVar[list] = []

    def __init__(self, model, transport, cap, *, slow=0.0, wrong=False):
        self.model, self.transport, self.cap = model, transport, cap
        self.route_thinking_level = self.plan_thinking_level = None
        self.slow, self.wrong = slow, wrong
        self.calls = 0
        FakeAdapter.created.append(self)

    async def warm_connection(self, **kwargs):
        return True

    async def aclose(self):
        pass

    async def parse_with_telemetry(
        self, *, system_prompt, input_payload, response_model
    ):
        self.calls += 1
        await asyncio.sleep(self.slow)
        if system_prompt == "R":
            parsed = HandsRouteSelection(group_indices=[0 if self.wrong else 2])
        else:
            parsed = HandsPlannerEnvelope.model_validate(
                {
                    "decision": "action",
                    "operation": "open_app",
                    "parameters_json": '{"app": "Calculator"}',
                    "evidence": "Open Calculator",
                    "clarification_question": None,
                    "goal_requirements_json": None,
                }
            )
        return types.SimpleNamespace(
            parsed=parsed,
            usage={
                "input_tokens": 2000,
                "output_tokens": 20,
                "reasoning_tokens": 30,
                "total_tokens": 2050,
            },
        )


def args(tmp_path, **changes):
    values = {
        "out_dir": tmp_path,
        "models": "gemini-3.1-flash-lite,gemini-3.8-flash",
        "thinking": None,
        "repeat": 1,
        "max_output_tokens": 2048,
        "max_usd": None,
        "dry_run": False,
        "interval": 0.0,
        "observe": 10.0,
        "goal": diag.GOAL,
        "inr_per_usd": None,
    }
    values.update(changes)
    return types.SimpleNamespace(**values)


@pytest.fixture
def fake(monkeypatch):
    FakeAdapter.created = []
    monkeypatch.setenv("JARVIS_GEMINI_PAID_API_KEY", "AIza" + "P" * 35)
    monkeypatch.setenv("GOOGLE_API_KEY", "AIza" + "F" * 35)
    monkeypatch.setattr(diag, "capture_real_requests", fake_capture)
    monkeypatch.setattr(
        paid, "build_paid_adapter", lambda m, t, cap: FakeAdapter(m, t, cap)
    )


def test_plan_never_includes_unsupported_thinking():
    pairs = paid.build_plan(["gemini-3.8-flash"], 1, "minimal")
    assert pairs == []
    pairs = paid.build_plan(["gemini-3.1-flash-lite", "gemini-3.8-flash"], 2, None)
    assert {
        p.config.thinking for p in pairs if p.config.model == "gemini-3.8-flash"
    } == {"low"}
    assert len(pairs) == 2 * (2 * 2 + 1 * 2)


def test_maximum_cost_is_input_bound_plus_output_cap():
    pairs = paid.build_plan(["gemini-3.1-flash-lite"], 1, "low")[:1]
    cost = paid.max_cost_usd(pairs, 10_000, 20_000, 2048, TODAY)
    expected = (10_000 * 0.25 + 2048 * 1.50 + 20_000 * 0.25 + 2048 * 1.50) / 1e6
    assert cost == pytest.approx(expected)
    # Introductory 3.8 Flash price ends with 2026.
    assert paid.price("gemini-3.8-flash", TODAY) == (0.75, 3.75)
    assert paid.price("gemini-3.8-flash", dt.date(2027, 1, 1)) == (1.50, 7.50)


def test_actual_cost_includes_thinking_and_falls_back_to_bound():
    usage = {"input_tokens": 1000, "output_tokens": 10, "reasoning_tokens": 90}
    assert paid.actual_cost_usd(usage, "gemini-3.1-flash-lite", TODAY, 9.0) == (
        pytest.approx((1000 * 0.25 + 100 * 1.50) / 1e6)
    )
    assert paid.actual_cost_usd({}, "gemini-3.1-flash-lite", TODAY, 9.0) == 9.0


def test_nothing_is_sent_without_cost_approval(tmp_path, fake, capsys):
    assert asyncio.run(paid.run(args(tmp_path))) == 3
    out = capsys.readouterr().out
    assert "MAXIMUM estimated cost" in out and "Not sent" in out
    assert FakeAdapter.created == []
    low = asyncio.run(paid.run(args(tmp_path, max_usd=0.000001)))
    assert low == 3 and FakeAdapter.created == []


def test_dry_run_sends_nothing(tmp_path, fake, capsys):
    assert asyncio.run(paid.run(args(tmp_path, dry_run=True, max_usd=1.0))) == 0
    assert FakeAdapter.created == []
    assert "Dry run" in capsys.readouterr().out


def test_missing_paid_key_sends_nothing(tmp_path, fake, monkeypatch):
    monkeypatch.delenv("JARVIS_GEMINI_PAID_API_KEY")
    assert asyncio.run(paid.run(args(tmp_path, max_usd=1.0))) == 2
    assert FakeAdapter.created == []


def test_approved_run_reports_cost_latency_and_recommends(tmp_path, fake):
    assert asyncio.run(paid.run(args(tmp_path, max_usd=1.0, inr_per_usd=90.0))) == 0
    report = next(tmp_path.glob("paid-planner-benchmark-*.md")).read_text("utf-8")
    data = json.loads(
        next(tmp_path.glob("paid-planner-benchmark-*.json")).read_text("utf-8")
    )
    rec = json.loads((tmp_path / "paid-planner-recommendation.json").read_text("utf-8"))
    assert len(data["pairs"]) == 2 * 2 + 1 * 2
    assert all(p["route"]["cost_usd"] > 0 for p in data["pairs"])
    assert data["spend_usd"] < 0.05
    # Cheapest qualified configuration wins.
    assert rec["paid_hands_model"] == "gemini-3.1-flash-lite"
    assert "route->plan" in report and "qualified" in report.lower()
    everything = report + json.dumps(data) + json.dumps(rec)
    assert "PPPPPPPP" not in everything and "FFFFFFFF" not in everything
    # The pricing candidate is accepted by the production reviewed-price loader.
    from jarvis.model_routing.runtime import _reviewed_prices

    path = tmp_path / "paid-planner-pricing-candidate.json"
    # Validate at the candidate's own start (it begins on the run's date); a
    # fixed date here failed from 15 Dec 2026 onwards.
    start = json.loads(path.read_text())["prices"][0]["profile"]["effective_from_epoch"]
    prices, error = _reviewed_prices(path, start + 60)
    assert error is None
    assert ("gemini-3.1-flash-lite", "structured") in prices


def test_wrong_answers_never_qualify(tmp_path, fake, monkeypatch):
    monkeypatch.setattr(
        paid, "build_paid_adapter", lambda m, t, cap: FakeAdapter(m, t, cap, wrong=True)
    )
    assert asyncio.run(paid.run(args(tmp_path, max_usd=1.0))) == 0
    assert not (tmp_path / "paid-planner-recommendation.json").exists()


def test_spend_limit_stops_the_run_early(tmp_path, fake, monkeypatch):
    # Allow the maximum check to pass, then make the actual cost huge.
    monkeypatch.setattr(paid, "actual_cost_usd", lambda *a, **k: 0.3)
    plan = paid.build_plan(["gemini-3.1-flash-lite", "gemini-3.8-flash"], 1, None)
    maximum = paid.max_cost_usd(
        plan, 2000, 2000, 2048, dt.datetime.now().astimezone().date()
    )
    assert asyncio.run(paid.run(args(tmp_path, max_usd=max(maximum, 1.0)))) == 0
    data = json.loads(
        next(tmp_path.glob("paid-planner-benchmark-*.json")).read_text("utf-8")
    )
    assert data["spend_usd"] <= max(maximum, 1.0)
    assert data["environment"]["stop reason"].startswith("spend limit")


def test_diagnostic_paid_flag_delegates(monkeypatch, tmp_path):
    seen = {}
    monkeypatch.setattr(paid, "main", lambda argv: seen.setdefault("argv", argv) and 0)
    diag.main(["--paid", "--out-dir", str(tmp_path), "--dry-run"])
    assert seen["argv"] == ["--out-dir", str(tmp_path), "--dry-run"]
