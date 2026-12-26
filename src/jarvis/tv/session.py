"""Build a live TV agent from config: camera eyes, Gemini brain, VIDAA hands.

This is the only module that touches the camera, OpenCV and the network, so the
rest of the package stays testable without them. :func:`open_session` wires a
started camera, a connected VIDAA remote and the paid brain into a ready
:class:`~jarvis.tv.agent.TvAgent`, and hands back a ``close`` to release them.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass, field

from jarvis.tv.agent import TvAgent
from jarvis.tv.config import TvConfig
from jarvis.tv.models import StepRecord, TvAgentError

LOGGER = logging.getLogger(__name__)


@dataclass(slots=True)
class TvSession:
    agent: TvAgent
    _closers: list[Callable[[], None]] = field(default_factory=list)

    def close(self) -> None:
        for closer in reversed(self._closers):
            try:
                closer()
            except Exception:
                LOGGER.debug("TV session closer failed", exc_info=True)
        self._closers.clear()


def open_session(
    config: TvConfig,
    *,
    confirm: Callable[[str], bool] | None = None,
    on_step: Callable[[StepRecord], None] | None = None,
) -> TvSession:
    if not config.configured:
        raise TvAgentError(
            "TV is not configured: set JARVIS_TV_HOST and JARVIS_TV_MAC "
            "(the owner-verified TV IP and MAC)."
        )

    from jarvis.operator.brain import build_brain
    from jarvis.tv.calibration import load_calibration
    from jarvis.tv.remote import build_remote
    from jarvis.tv.screen_reader import ScreenReader
    from jarvis.vision.camera import OpenCVCameraConfig, OpenCVCameraSource

    closers: list[Callable[[], None]] = []
    try:
        camera = OpenCVCameraSource(
            OpenCVCameraConfig(
                device_index=config.camera_device_index,
                width=config.camera_width,
                height=config.camera_height,
                backend=config.camera_backend,
            )
        )
        camera.start()
        closers.append(camera.close)

        def capture():
            frame = camera.latest(timeout_seconds=config.read_timeout_seconds)
            return None if frame is None else frame.image

        brain = build_brain()
        remote = build_remote(config)
        closers.append(remote.close)
        reader = ScreenReader(
            capture, brain, calibration=load_calibration(config.calibration_path)
        )
        agent = TvAgent(
            reader,
            remote,
            max_steps=config.max_steps,
            settle_seconds=config.settle_seconds,
            confirm=confirm,
            on_step=on_step,
        )
    except Exception:
        for closer in reversed(closers):
            try:
                closer()
            except Exception:
                LOGGER.debug("closer failed during failed open", exc_info=True)
        raise

    return TvSession(agent=agent, _closers=closers)
