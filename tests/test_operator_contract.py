"""The operator's execution contract (review 25 Dec 2026, second round).

Each case here was reproduced against #385's first version (it accepted or
allowed what it should not) before the contract replaced it.
"""

from __future__ import annotations

import asyncio
from datetime import date
from types import SimpleNamespace

import pytest

from jarvis.operator.brain import SpendLedger, SpendLimitReached
from jarvis.operator.outcome import (
    Effect,
    EffectLog,
    ScreenLine,
    retry_allowed,
    screen_fingerprint,
    verify_completion,
)
from jarvis.operator.task import OperatorTask, Screen


def _done(
    evidence, lines, *, goal="Send hi to Arjun", log=None, baseline=None, submit=False
):
    return verify_completion(
        goal=goal,
        evidence=evidence,
        lines=tuple(ScreenLine(t, e) for t, e in lines),
        baseline=baseline or {},
        log=log or EffectLog(),
        submit_window=submit,
    )[0]


def _sent(text="hi", *, enter_state="delivered"):
    log = EffectLog()
    log.add(Effect("type", "Chat", "Message", text, 0, state="delivered"))
    log.add(
        Effect(
            "press_keys", "Chat", "", "ENTER", 0, consequential=True, state=enter_state
        )
    )
    return log


# -- completion --------------------------------------------------------------------


def test_a_different_recipient_is_never_an_ocr_slip():
    # Reproduced: accepted by the one-word substitution tolerance.
    assert not _done("message sent to arjun", [("Message sent to Meena", False)])
    # A letter misread in a long word, or a 0 for an o, is still tolerated.
    assert _done(
        "report saved to documents",
        [("Report saved to Dacuments", False)],
        goal="save the report",
    )
    assert _done(
        "aur bhai kahan ho", [("aur bhai kahan h0", False)], goal="aur bhai kahan ho"
    )


def test_unrelated_new_text_is_not_completion():
    # Reproduced: a new "Settings" label accepted for a messaging task.
    assert not _done("settings", [("Settings", False)], submit=True, log=_sent())
    assert not _done("settings", [("Settings", False)], goal="Open Notepad")


def test_text_in_a_box_is_not_sent_in_any_language():
    # Reproduced: a Hindi send instruction with the text still in the box.
    hindi = "Arjun ko hi bhejo"
    assert not _done("hi", [("hi", True)], goal=hindi, submit=True)
    # Typed, never sent with the owner's yes: not done.
    log = EffectLog()
    log.add(Effect("type", "Chat", "Message", "hi", 0, state="delivered"))
    assert not _done(
        "hi", [("hi", False), ("", True)], goal=hindi, submit=True, log=log
    )
    # Sent with a yes, box empty, the message shows as a new line: done.
    assert _done(
        "hi", [("hi", False), ("", True)], goal=hindi, submit=True, log=_sent()
    )
    # Sent but the text is still in the box: not done.
    assert not _done("hi", [("hi", True)], goal=hindi, submit=True, log=_sent())
    # The evidence must be what was sent.
    assert not _done(
        "arjun",
        [("hi", False), ("Arjun", False), ("", True)],
        goal=hindi,
        submit=True,
        log=_sent(),
    )


def test_an_old_identical_message_is_not_the_new_one():
    lines = [("hi", False), ("", True)]
    assert not _done("hi", lines, submit=True, log=_sent(), baseline={"hi": 1})
    assert _done(
        "hi", [*lines, ("hi", False)], submit=True, log=_sent(), baseline={"hi": 1}
    )


def test_unknown_outcomes_block_completion_and_typing_goals_still_finish():
    assert not _done(
        "hi", [("hi", False), ("", True)], submit=True, log=_sent(enter_state="unknown")
    )
    # No window that sends, no consequential step: the editor's text is the result.
    log = EffectLog()
    log.add(Effect("type", "Notepad", "Text editor", "hello", 0, state="delivered"))
    assert _done("hello", [("hello", True)], goal="Type hello in Notepad", log=log)


# -- the step contract --------------------------------------------------------------


class _Steps:
    def __init__(self, results):
        self.results = list(results)
        self.calls, self.confirmed_calls, self.declined_calls = [], [], 0
        self.desktop = SimpleNamespace(
            context=SimpleNamespace(
                controls={"r2": {"name": "Message"}, "r9": {"name": "Message"}}
            )
        )

    async def step(self, args):
        self.calls.append(args)
        return self.results.pop(0)

    async def confirmed(self, args, words):
        self.confirmed_calls.append(args)
        return getattr(self, "confirmed_result", {"ok": True, "status": "succeeded"})

    def declined(self):
        self.declined_calls += 1

    def stop(self):
        pass


def _task(steps):
    async def announce(_text):
        return None

    return OperatorTask(
        "Send hi to Arjun", SimpleNamespace(model="m"), steps, announce=announce
    )


def _screen(*texts, window="Chat - Arjun", submit=False):
    return Screen(
        "", None, "", tuple(ScreenLine(t) for t in texts), "Chat", window, submit
    )


UNKNOWN = {"ok": False, "status": "outcome_unknown", "execution_outcome": "unknown"}
OK = {"ok": True, "status": "succeeded"}


@pytest.mark.asyncio
async def test_an_unknown_step_is_not_repeated_through_another_ref():
    steps = _Steps([UNKNOWN, OK])
    task = _task(steps)
    before = _screen("Chat", "Message")
    assert (
        await task._effect(
            "type", {"action": "type", "element": "r2", "text": "hi"}, before, 0
        )
    ) == UNKNOWN
    after = _screen("Chat", "Message", "hi")  # the screen changed: it probably happened
    # Reproduced: a different ref for the same control slipped past the guard.
    refused = await task._effect(
        "type", {"action": "type", "element": "r9", "text": "hi"}, after, 0
    )
    assert refused is None and len(steps.calls) == 1
    assert "probably happened" in task._notes[-1]


@pytest.mark.asyncio
async def test_a_retry_needs_jarvis_to_see_that_nothing_happened():
    steps = _Steps([UNKNOWN, OK])
    task = _task(steps)
    before = _screen("Chat", "Message")
    await task._effect(
        "type", {"action": "type", "element": "r2", "text": "hi"}, before, 0
    )
    # Reproduced: the model's own "retry" flag was enough. Now only an
    # unchanged screen (observed by JARVIS) allows the retry.
    retried = await task._effect(
        "type",
        {"action": "type", "element": "r2", "text": "hi"},
        _screen("Chat", "Message"),
        0,
    )
    assert retried == OK and len(steps.calls) == 2
    assert [e.state for e in task._log.effects] == ["not_done", "delivered"]
    effect = Effect(
        "type", "Chat", "Message", "hi", 0, before=screen_fingerprint(before.lines)
    )
    assert retry_allowed(effect, before.lines) and not retry_allowed(
        effect, _screen("x").lines
    )


@pytest.mark.asyncio
async def test_a_correction_during_the_confirmation_question_cancels_the_step():
    steps = _Steps(
        [{"ok": False, "status": "confirmation_required", "confirm": "press ENTER"}]
    )
    task = _task(steps)

    async def ask(_question):
        task.steer("no, send it to Meena instead")  # correction while being asked
        return "yes"

    task._ask_owner = ask
    result = await task._effect(
        "press_keys", {"action": "press_keys", "keys": "ENTER"}, _screen("Chat"), 0
    )
    # Reproduced: the old action ran after the yes. Now it is obsolete.
    assert result is None and steps.confirmed_calls == [] and steps.declined_calls == 1
    assert (
        task._log.effects[-1].state == "requested"
        or task._log.effects[-1].state == "not_done"
    )
    assert any("corrected the task" in note for note in task._notes)


@pytest.mark.asyncio
async def test_a_stale_decision_is_never_attempted():
    steps = _Steps([OK])
    task = _task(steps)
    task.steer("actually do something else")  # revision 1
    assert (
        await task._effect(
            "type",
            {"action": "type", "element": "r2", "text": "hi"},
            _screen("Chat"),
            0,
        )
        is None
    )
    assert steps.calls == [] and task._log.effects[-1].state == "invalidated"


# -- spending ------------------------------------------------------------------------


def test_a_damaged_ledger_stays_locked_for_every_task_that_day(tmp_path):
    path = tmp_path / "operator_spend.json"
    path.write_text("{bad")
    today = lambda: date(2026, 12, 25)
    first = SpendLedger(path, limit_inr=50, today=today)
    with pytest.raises(SpendLimitReached):
        first.check()
    # Reproduced: a new task the same day started again from zero.
    second = SpendLedger(path, limit_inr=50, today=today)
    with pytest.raises(SpendLimitReached):
        second.check()
    with pytest.raises(SpendLimitReached):
        second.reserve(0.0001)
    assert list(tmp_path.glob("operator_spend.json.unreadable-*"))
    SpendLedger(
        path, limit_inr=50, today=lambda: date(2026, 12, 26)
    ).check()  # next day


def test_reservations_enforce_the_limit_and_are_shared(tmp_path):
    path = tmp_path / "operator_spend.json"
    today = lambda: date(2026, 12, 25)
    one = SpendLedger(path, limit_inr=10, today=today)
    two = SpendLedger(path, limit_inr=10, today=today)  # another task, same day
    token = one.reserve(0.08)  # Rs 7.04 reserved
    with pytest.raises(SpendLimitReached):
        two.reserve(0.05)  # would pass Rs 10 together with the reservation
    one.settle(token, 0.01)  # real cost Rs 0.88: the rest is released
    assert abs(two.spent_today_inr() - 0.88) < 1e-9
    kept = two.reserve(0.05)
    two.settle(kept, None)  # billing unknown (failed after sending): counted
    assert abs(one.spent_today_inr() - (0.88 + 4.4)) < 1e-9


def test_every_brain_attempt_reserves_and_a_failed_attempt_stays_counted(
    tmp_path, monkeypatch
):
    from jarvis.operator import brain as brain_module

    ledger = SpendLedger(
        tmp_path / "s.json", limit_inr=50, today=lambda: date(2026, 12, 25)
    )
    usage = SimpleNamespace(
        candidates_token_count=10, thoughts_token_count=0, prompt_token_count=100
    )
    calls = []

    class Models:
        def generate_content(self, **_):
            calls.append(1)
            if len(calls) == 1:
                raise RuntimeError("503 overloaded")
            return SimpleNamespace(text="{}", usage_metadata=usage)

    brain = brain_module.GeminiOperatorBrain.__new__(brain_module.GeminiOperatorBrain)
    brain.model, brain._ledger = "gemini-3.8-flash", ledger
    brain._client = SimpleNamespace(models=Models())
    monkeypatch.setattr(brain_module.time, "sleep", lambda _s: None)
    brain.ask("system", "text", None)
    bound = brain_module.max_call_usd("gemini-3.8-flash", "system", "text", None)
    real = brain_module.cost_usd("gemini-3.8-flash", 100, 10)
    expected = (bound + real) * brain_module.USD_TO_INR
    assert len(calls) == 2 and abs(ledger.spent_today_inr() - expected) < 1e-9


def test_the_execution_boundaries_are_protected():
    from jarvis.improvement.protected import protected_changes

    for path in (
        "src/jarvis/operator/outcome.py",
        "src/jarvis/operator/task.py",
        "src/jarvis/operator/brain.py",
        "src/jarvis/capabilities/desktop_interact.py",
        "src/jarvis/voice/desktop_tool.py",
        "src/jarvis/voice/hands_transaction.py",
    ):
        assert protected_changes([path]) == [path]


def test_asyncio_marker_available():
    assert asyncio.iscoroutinefunction(OperatorTask._effect)


# -- third review (25 Dec): the four remaining failure paths --------------------------


@pytest.mark.asyncio
async def test_an_approved_step_with_an_unknown_outcome_ends_the_task_and_is_never_repeated():
    """An unchanged screen does not prove a message did not reach a server."""
    steps = _Steps(
        [
            {"ok": False, "status": "confirmation_required", "confirm": "press ENTER"},
        ]
    )
    steps.confirmed_result = UNKNOWN
    task = _task(steps)
    said = []

    async def announce(text):
        said.append(text)

    task._announce = announce

    async def yes(_question):
        return "yes"

    task._ask_owner = yes
    screen = _screen("Chat", "Message", window="Chat - Arjun", submit=True)
    await task._effect(
        "press_keys", {"action": "press_keys", "keys": "ENTER"}, screen, 0
    )
    assert task.report.state == "unconfirmed"
    assert (
        "not sure whether that went through" in said[-1] and "Chat - Arjun" in said[-1]
    )
    # Reproduced on 32329c62: with the screen unchanged the same step was offered
    # again. Now it is never repeated, whatever the screen shows.
    task.report.state = "running"  # (as if the brain still tried)
    again = await task._effect(
        "press_keys", {"action": "press_keys", "keys": "ENTER"}, screen, 0
    )
    assert again is None and len(steps.calls) == 1 and len(steps.confirmed_calls) == 1
    assert "never repeats" in task._notes[-1]


@pytest.mark.asyncio
async def test_the_confirmation_names_the_window_jarvis_read_and_asks_to_check_the_recipient():
    steps = _Steps(
        [{"ok": False, "status": "confirmation_required", "confirm": "press ENTER"}]
    )
    task = _task(steps)
    asked = []

    async def ask(question):
        asked.append(question)
        return "no"

    task._ask_owner = ask
    screen = _screen("Chat", window="Fictional Chat - Meena", submit=True)
    await task._effect(
        "press_keys", {"action": "press_keys", "keys": "ENTER"}, screen, 0
    )
    assert 'in the window "Fictional Chat - Meena"' in asked[0]
    assert "check it is the right chat or recipient" in asked[0]


def test_a_reservation_that_cannot_be_saved_stops_the_paid_call(tmp_path, monkeypatch):
    from jarvis.operator import brain as brain_module
    from jarvis.operator.brain import SpendNotRecorded

    ledger = SpendLedger(
        tmp_path / "s.json", limit_inr=50, today=lambda: date(2026, 12, 25)
    )
    real_replace = brain_module.os.replace

    def disk_full(*_a, **_k):
        raise OSError("disk full")

    monkeypatch.setattr(brain_module.os, "replace", disk_full)
    # Reproduced on 32329c62: a token came back although nothing was saved.
    with pytest.raises(SpendNotRecorded):
        ledger.reserve(0.001)
    calls = []

    class Models:
        def generate_content(self, **_):
            calls.append(1)

    brain = brain_module.GeminiOperatorBrain.__new__(brain_module.GeminiOperatorBrain)
    brain.model, brain._ledger = "gemini-3.8-flash", ledger
    brain._client = SimpleNamespace(models=Models())
    with pytest.raises(SpendLimitReached):
        brain.ask("system", "text", None)
    assert calls == []  # the paid call never happened
    # A cost that could not be saved after a call: no further calls either.
    monkeypatch.setattr(brain_module.os, "replace", real_replace)
    token = ledger.reserve(0.001)
    monkeypatch.setattr(brain_module.os, "replace", disk_full)
    ledger.settle(token, 0.0005)
    monkeypatch.setattr(brain_module.os, "replace", real_replace)
    with pytest.raises(SpendNotRecorded):
        ledger.reserve(0.001)


def test_a_lock_that_cannot_be_saved_leaves_the_damaged_record_in_place(
    tmp_path, monkeypatch
):
    from jarvis.operator import brain as brain_module

    path = tmp_path / "operator_spend.json"
    path.write_text("{bad")
    today = lambda: date(2026, 12, 25)
    monkeypatch.setattr(
        brain_module.os,
        "replace",
        lambda *_a, **_k: (_ for _ in ()).throw(OSError("x")),
    )
    with pytest.raises(SpendLimitReached):
        SpendLedger(path, limit_inr=50, today=today).check()
    assert path.read_text() == "{bad"  # never a missing file that reads as zero
    with pytest.raises(SpendLimitReached):
        SpendLedger(path, limit_inr=50, today=today).check()
