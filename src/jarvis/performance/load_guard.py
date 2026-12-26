"""Pause JARVIS's camera while something heavy needs the PC, then bring it back.

Owner, 26 Dec 2026: "if I'm playing any game, for that time only visual
intelligence should be paused ... as soon as the game is stopped by me or by
JARVIS, it should be back". Nothing here knows any game: the guard looks at
the load that JARVIS itself does not cause.

* The PC is busy when processor, graphics card or memory is nearly used up in
  most samples of about 15 seconds; one short spike is not enough.
* The program behind it is remembered. When it closes, the camera returns
  after a few calm seconds. If it stays open (a game's menu, another window),
  the load has to stay low for a minute first, so the camera does not flap.

``JARVIS_VISION_AUTO_PAUSE=0`` switches this off.
"""

from __future__ import annotations

import ctypes
import logging
import os
import sys
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass

import psutil

LOGGER = logging.getLogger(__name__)

ENABLE_ENV = "JARVIS_VISION_AUTO_PAUSE"
SAMPLE_SECONDS = 3.0
_WINDOW = 5  # samples looked at together (15 s) ...
_BUSY_IN_WINDOW = 4  # ... and how many of them must be busy
_CALM_AFTER_EXIT = 2  # samples, once the program has closed
_CALM_WHILE_OPEN = 20  # samples (a minute), while it is still open
_CULPRIT_LEAST_CPU = 4.0  # percent of the whole processor
_NOTICE_SECONDS = 60.0


@dataclass(frozen=True, slots=True)
class Load:
    """What everything except JARVIS uses, in percent (None: not known)."""

    cpu: float
    gpu: float | None = None
    memory: float = 0.0

    def busy(self) -> bool:
        return self.cpu >= 75 or (self.gpu or 0) >= 80 or self.memory >= 94

    def calm(self) -> bool:
        return self.cpu < 55 and (self.gpu or 0) < 50 and self.memory < 90

    def __str__(self) -> str:
        gpu = "?" if self.gpu is None else f"{self.gpu:.0f}"
        return f"cpu={self.cpu:.0f}% gpu={gpu}% memory={self.memory:.0f}%"


@dataclass(frozen=True, slots=True)
class Program:
    pid: int
    created: float
    name: str


class LoadGuard:
    """Decides; ``pause`` and ``resume`` do. One thread calls ``step``."""

    def __init__(
        self,
        *,
        pause: Callable[[str], None],
        resume: Callable[[], None],
        sample: Callable[[], Load],
        find_program: Callable[[], Program | None],
        is_open: Callable[[Program], bool],
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._pause = pause
        self._resume = resume
        self._sample = sample
        self._find_program = find_program
        self._is_open = is_open
        self._clock = clock
        self._recent: deque[bool] = deque(maxlen=_WINDOW)
        self._calm = 0
        self._noticed = float("-inf")
        self.paused = False
        self.program: Program | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def step(self) -> None:
        load = self._sample()
        self._recent.append(load.busy())
        busy = sum(self._recent) >= _BUSY_IN_WINDOW
        if not self.paused:
            if busy:
                self.program = self._find_program()
                self.paused, self._calm = True, 0
                name = self.program.name if self.program else ""
                LOGGER.info(
                    "Heavy load: camera pauses | program=%s | %s", name or "-", load
                )
                self._pause(name)
            elif not load.calm() and self._clock() - self._noticed > _NOTICE_SECONDS:
                self._noticed = self._clock()
                LOGGER.info("PC load is high but not heavy | %s", load)
            return
        closed = self.program is not None and not self._is_open(self.program)
        if closed and busy:
            # Something else is heavy now.
            self.program, closed = self._find_program(), False
        self._calm = (
            self._calm + 1 if (load.calm() or (closed and not load.busy())) else 0
        )
        if self._calm >= (_CALM_AFTER_EXIT if closed else _CALM_WHILE_OPEN):
            LOGGER.info(
                "Load is low again: camera returns | program_closed=%s | %s",
                closed,
                load,
            )
            self.paused, self.program = False, None
            self._recent.clear()
            self._resume()

    def start(self) -> None:
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._run, name="jarvis-load-guard", daemon=True
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        thread = self._thread
        if thread is not None:
            thread.join(timeout=3.0)

    def _run(self) -> None:
        failures = 0
        while not self._stop.wait(SAMPLE_SECONDS):
            try:
                self.step()
                failures = 0
            except Exception:
                failures += 1
                LOGGER.warning("PC load could not be checked", exc_info=True)
                if failures >= 5:
                    # Never leave the camera off because the guard is broken.
                    if self.paused:
                        self.paused = False
                        self._resume()
                    return


class LoadSampler:
    """Whole-PC load without JARVIS's own processor use."""

    def __init__(self) -> None:
        self._own = psutil.Process()
        self._gpu = _nvidia_utilization()
        psutil.cpu_percent()
        self._own.cpu_percent()

    def __call__(self) -> Load:
        own = self._own.cpu_percent() / (psutil.cpu_count() or 1)
        memory = psutil.virtual_memory()
        return Load(
            cpu=max(0.0, psutil.cpu_percent() - own),
            gpu=self._gpu() if self._gpu is not None else None,
            memory=100.0 * (1 - memory.available / memory.total),
        )


def _nvidia_utilization() -> Callable[[], float | None] | None:
    """The graphics card's load from the driver's own library (no program run)."""

    class Utilization(ctypes.Structure):
        _fields_ = (("gpu", ctypes.c_uint), ("memory", ctypes.c_uint))

    try:
        library = (
            ctypes.WinDLL("nvml.dll")
            if sys.platform == "win32"
            else ctypes.CDLL("libnvidia-ml.so.1")
        )
        handle = ctypes.c_void_p()
        if library.nvmlInit_v2() != 0:
            return None
        if library.nvmlDeviceGetHandleByIndex_v2(0, ctypes.byref(handle)) != 0:
            return None
        read = library.nvmlDeviceGetUtilizationRates
        read.argtypes = (ctypes.c_void_p, ctypes.POINTER(Utilization))
    except (OSError, AttributeError):
        LOGGER.info("Graphics load is unknown; processor and memory are watched")
        return None

    def utilization() -> float | None:
        value = Utilization()
        if read(handle, ctypes.byref(value)) != 0:
            return None
        return float(value.gpu)

    return utilization


def _foreground_pid() -> int:
    if sys.platform != "win32":
        return 0
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32")
    user32.GetForegroundWindow.restype = wintypes.HWND
    user32.GetWindowThreadProcessId.argtypes = (
        wintypes.HWND,
        ctypes.POINTER(wintypes.DWORD),
    )
    pid = wintypes.DWORD(0)
    user32.GetWindowThreadProcessId(user32.GetForegroundWindow(), ctypes.byref(pid))
    return int(pid.value)


def heaviest_program(seconds: float = 1.0) -> Program | None:
    """The program using the processor most; the one in front wins if it works.

    A game stands out on the processor too, so the graphics card's per-program
    figures, which Windows does not give cheaply, are not needed.
    """

    own = {os.getpid(), 0, 4}
    try:
        own.update(child.pid for child in psutil.Process().children(recursive=True))
    except psutil.Error:
        pass

    def times() -> dict[int, float]:
        found = {}
        for process in psutil.process_iter():
            if process.pid in own:
                continue
            try:
                used = process.cpu_times()
            except (psutil.Error, OSError):
                continue
            found[process.pid] = used.user + used.system
        return found

    before, started = times(), time.monotonic()
    time.sleep(seconds)
    after = times()
    scale = 100 / max(0.1, time.monotonic() - started) / (psutil.cpu_count() or 1)
    shares = {
        pid: (value - before[pid]) * scale
        for pid, value in after.items()
        if pid in before
    }
    front = _foreground_pid()
    pid = front if shares.get(front, 0) >= _CULPRIT_LEAST_CPU else None
    if pid is None:
        pid = max(shares, key=shares.__getitem__, default=None)
    if pid is None or shares[pid] < _CULPRIT_LEAST_CPU:
        return None
    try:
        process = psutil.Process(pid)
        return Program(pid, process.create_time(), process.name())
    except (psutil.Error, OSError):
        return None


def program_is_open(program: Program) -> bool:
    try:
        return psutil.Process(program.pid).create_time() == program.created
    except psutil.NoSuchProcess:
        return False
    except (psutil.Error, OSError):
        return psutil.pid_exists(program.pid)


def build_load_guard(vision) -> LoadGuard | None:
    if os.environ.get(ENABLE_ENV, "").strip().casefold() in {"0", "false", "off", "no"}:
        return None
    return LoadGuard(
        pause=vision.pause,
        resume=vision.resume,
        sample=LoadSampler(),
        find_program=heaviest_program,
        is_open=program_is_open,
    )
