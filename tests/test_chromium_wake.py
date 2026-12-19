"""Waking Chromium-based (WebView2/Electron) accessibility trees: owner run 19 Dec."""

from __future__ import annotations

import time

from tests.hcu_fake_daemon import FakeHcuDaemon, notepad

from jarvis.computer.chromium_wake import ChromiumTreeWaker, WakeReport
from jarvis.computer.hcu_engine import HcuDesktopEngine


class _Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def test_a_window_without_renderers_is_left_alone():
    touched = []
    waker = ChromiumTreeWaker(
        find_renderers=lambda pid: [], touch_page_root=touched.append
    )
    assert waker.wake(42).state == "not_chromium"
    assert touched == []


def test_renderers_are_woken_once_then_cached():
    clock = _Clock()
    touched = []

    def touch(hwnd):
        touched.append(hwnd)
        return True

    waker = ChromiumTreeWaker(
        find_renderers=lambda pid: [7, 8], touch_page_root=touch, clock=clock
    )
    first = waker.wake(42)
    assert first.state == "woken" and first.observe_again and first.renderers == 2
    assert waker.wake(42).state == "already_awake"
    assert touched == [7, 8]
    clock.now += 61  # stale: asked again (cheap when the tree already exists)
    assert waker.wake(42).state == "woken"
    assert touched == [7, 8, 7, 8]


def test_a_hung_renderer_is_skipped_not_waited_on_again():
    clock = _Clock()

    def hang(hwnd):
        time.sleep(1.0)
        return True

    waker = ChromiumTreeWaker(
        find_renderers=lambda pid: [9], touch_page_root=hang, clock=clock, timeout=0.05
    )
    started = time.perf_counter()
    assert waker.wake(42).state == "timeout"
    assert time.perf_counter() - started < 0.5
    assert waker.wake(42).state == "already_awake"  # skipped, not waited on


def test_failures_never_raise():
    def broken(pid):
        raise OSError("no windows")

    assert ChromiumTreeWaker(find_renderers=broken).wake(42).state == "unavailable"
    assert ChromiumTreeWaker(find_renderers=lambda p: [1]).wake(None).state == (
        "unavailable"
    )


class _FakeWaker:
    def __init__(self, states):
        self.states = list(states)
        self.pids = []

    def wake(self, pid):
        self.pids.append(pid)
        return WakeReport(self.states.pop(0) if self.states else "already_awake")


def _observes(daemon):
    return sum(1 for mode, _ in daemon.calls if mode == "observe")


def test_engine_observes_again_after_waking_a_chromium_window():
    daemon = FakeHcuDaemon(notepad())
    waker = _FakeWaker(["woken"])
    engine = HcuDesktopEngine(transport_factory=lambda: daemon, waker=waker)
    observation = engine.observe("w1")
    assert observation.elements
    assert _observes(daemon) == 2
    assert waker.pids and engine.last_wake == "woken"
    # Later observations of the same window wake first and read once.
    engine.observe("w1")
    assert _observes(daemon) == 3


def test_engine_reads_once_when_nothing_needed_waking():
    daemon = FakeHcuDaemon(notepad())
    engine = HcuDesktopEngine(
        transport_factory=lambda: daemon, waker=_FakeWaker(["not_chromium"])
    )
    engine.observe("w1")
    assert _observes(daemon) == 1


def test_engine_without_waker_behaves_as_before():
    daemon = FakeHcuDaemon(notepad())
    engine = HcuDesktopEngine(transport_factory=lambda: daemon, waker=None)
    engine.observe("w1")
    assert _observes(daemon) == 1


def test_a_broken_waker_never_breaks_observe():
    class Broken:
        def wake(self, pid):
            raise RuntimeError("COM died")

    daemon = FakeHcuDaemon(notepad())
    engine = HcuDesktopEngine(transport_factory=lambda: daemon, waker=Broken())
    assert engine.observe("w1").elements
