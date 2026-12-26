"""Owner, 26 Dec 2026: pause only the camera while a game runs, then bring it back."""

from __future__ import annotations

import os
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

import numpy as np
import pytest

from jarvis.performance import load_guard
from jarvis.performance.load_guard import Load, LoadGuard, Program
from jarvis.vision.camera import (
    OpenCVCameraConfig,
    OpenCVCameraSource,
    SwitchableCameraSource,
)
from jarvis.vision.follow import FollowConfig, FollowController
from jarvis.vision.runtime import VisionRuntime
from jarvis.vision.service import VisionService
from jarvis.vision.targeting import TargetManager

IDLE, GAME = Load(20, 10, 50), Load(60, 98, 80)
GTA = Program(77, 1.0, "game.exe")


class World:
    def __init__(self):
        self.load, self.open, self.now = IDLE, True, 0.0
        self.found = GTA
        self.events = []
        self.guard = LoadGuard(
            pause=lambda name: self.events.append(("pause", name)),
            resume=lambda: self.events.append(("resume",)),
            sample=lambda: self.load,
            find_program=lambda: self.found,
            is_open=lambda _program: self.open,
            clock=lambda: self.now,
        )

    def run(self, load, seconds):
        """Seconds until the first new event, or None."""

        self.load, before = load, len(self.events)
        for step in range(round(seconds / load_guard.SAMPLE_SECONDS)):
            self.now += load_guard.SAMPLE_SECONDS
            self.guard.step()
            if len(self.events) > before:
                return (step + 1) * load_guard.SAMPLE_SECONDS
        return None


def test_a_game_pauses_the_camera_and_closing_it_brings_it_back():
    world = World()
    assert world.run(IDLE, 300) is None
    assert world.run(GAME, 60) <= 15
    assert world.events == [("pause", "game.exe")]
    assert world.run(GAME, 3600) is None
    world.open = False
    assert world.run(IDLE, 60) <= 6
    assert world.events[1:] == [("resume",)]


def test_a_short_spike_does_nothing():
    world = World()
    for _ in range(20):
        assert world.run(GAME, 6) is None
        assert world.run(IDLE, 15) is None


def test_a_game_menu_does_not_make_the_camera_flap():
    world = World()
    world.run(GAME, 60)
    for _ in range(5):
        assert world.run(IDLE, 45) is None  # paused menu, still open
        assert world.run(GAME, 30) is None
    assert world.run(IDLE, 120) == 60  # left open and unused


def test_the_next_heavy_program_keeps_it_paused():
    world = World()
    world.run(GAME, 60)
    world.open = False
    assert world.run(GAME, 60) is None  # something else took over
    world.open = True
    assert world.run(IDLE, 30) is None
    world.open = False
    assert world.run(IDLE, 30) <= 6


def test_processor_or_memory_alone_is_enough():
    assert Load(90, None, 40).busy()
    assert Load(20, 5, 96).busy()
    assert not Load(60, 70, 85).busy()
    assert not Load(60, 70, 85).calm()


def test_a_broken_guard_never_leaves_the_camera_off(monkeypatch):
    monkeypatch.setattr(load_guard, "SAMPLE_SECONDS", 0.001)
    world = World()
    world.run(GAME, 60)
    if not world.guard.paused:  # SAMPLE_SECONDS is patched
        world.guard.paused = True
    world.guard._sample = lambda: 1 / 0
    world.guard.start()
    world.guard._thread.join(3)
    assert world.events[-1] == ("resume",)


def test_the_real_program_is_found_and_seen_closing():
    busy = subprocess.Popen([sys.executable, "-c", "while True: pass"])
    try:
        # Not a child of JARVIS on the owner's PC; here it is one.
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(load_guard, "_CULPRIT_LEAST_CPU", 0.5)
            patch.setattr(load_guard.psutil.Process, "children", lambda *_a, **_k: [])
            program = load_guard.heaviest_program(1.0)
        assert program is not None
        assert program.pid != os.getpid()
        mine = Program(busy.pid, load_guard.psutil.Process(busy.pid).create_time(), "x")
        assert load_guard.program_is_open(mine)
    finally:
        busy.kill()
        busy.wait()
    assert not load_guard.program_is_open(mine)
    load = load_guard.LoadSampler()()
    assert 0 <= load.cpu <= 100 and 0 < load.memory < 100


def test_it_can_be_switched_off(monkeypatch):
    monkeypatch.setenv(load_guard.ENABLE_ENV, "0")
    assert load_guard.build_load_guard(None) is None


# --- the real vision service with a real camera source ---------------------------


class Capture:
    opened = 0
    fail = False

    def __init__(self, *_args):
        self._open = not self.fail
        type(self).opened += self._open

    def isOpened(self):
        return self._open

    def read(self):
        time.sleep(0.002)
        return self._open, np.zeros((4, 4, 3), np.uint8)

    def set(self, *_):
        return True

    def release(self):
        if self._open:
            type(self).opened -= 1
        self._open = False


def wait(condition, seconds=3.0):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.01)
    return False


def test_the_camera_really_closes_and_returns(monkeypatch):
    monkeypatch.setattr("jarvis.vision.service._CAMERA_RETRY_SECONDS", 0.05)
    Capture.opened, Capture.fail = 0, False
    source = OpenCVCameraSource(
        OpenCVCameraConfig(), capture_factory=lambda *a: Capture(*a)
    )
    detections, pairs, told = [], [], []
    runtime = VisionRuntime(
        camera=SwitchableCameraSource({"lenovo": source}, default_source="lenovo"),
        detector=SimpleNamespace(detect=lambda f: detections.append(f.frame_id) or []),
        tracker=SimpleNamespace(update=lambda *_a, **_k: []),
        target_manager=TargetManager(lost_timeout_seconds=1.0),
        follow_controller=FollowController(FollowConfig()),
        ptz=SimpleNamespace(close=lambda: None),
        config=_config(),
    )
    service = VisionService(
        runtime,
        perception_fps=100,
        frame_pair_tap=lambda frame, _s: pairs.append(frame.frame_id),
    )
    service.pause_observer = lambda paused, program: told.append((paused, program))
    service.start()
    try:
        assert wait(lambda: len(detections) > 3 and pairs)
        service.pause("game.exe")
        assert wait(lambda: told == [(True, "game.exe")])
        assert Capture.opened == 0  # the camera light is off
        time.sleep(0.15)
        seen = len(detections)
        time.sleep(0.15)
        assert len(detections) == seen  # and nothing is computed
        assert service.running and service.report()["paused"] is True
        assert service.report()["paused_for"] == "game.exe"

        # Another program holds the camera at first: JARVIS keeps trying.
        Capture.fail = True
        service.resume()
        time.sleep(0.2)
        assert len(told) == 1
        Capture.fail = False
        assert wait(lambda: len(told) == 2)
        paired = len(pairs)
        assert wait(lambda: len(detections) > seen + 3 and len(pairs) > paired)
        assert service.report()["paused"] is False
        assert detections == sorted(set(detections))  # frame numbers go on

        service.pause("game.exe")
        assert wait(lambda: len(told) == 3)
    finally:
        service.stop()  # also while paused
    assert Capture.opened == 0
    assert not any(t.name.startswith("jarvis-vision") for t in threading.enumerate())


def _config():
    from jarvis.vision.runtime import VisionRuntimeConfig

    return VisionRuntimeConfig(require_head_for_lock=False)


@pytest.mark.asyncio
async def test_paused_is_not_reported_as_an_empty_room():
    from jarvis.voice.vision_tools import VisionAgentTools

    report = {
        "status": {"visible_people": 1, "visible_heads": 1},
        "recent_events": [],
        "camera": {},
        "paused": True,
        "paused_for": "game.exe",
    }
    tools = VisionAgentTools(SimpleNamespace(report=lambda **_: dict(report)))
    answer = await tools.inspect_vision(None)
    assert answer["paused"] is True and answer["paused_for"] == "game.exe"
    assert answer["status"]["visible_people"] is None
