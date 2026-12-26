"""Background ownership boundary for integrated JARVIS vision."""

from __future__ import annotations

import logging
import math
import os
import queue
import sys
import time
from collections.abc import Callable
from pathlib import Path
from threading import Event, RLock, Thread

from jarvis.vision.camera import CameraSource, CapturedFrame
from jarvis.vision.diagnostics import VisionDiagnostics
from jarvis.vision.observer import VisionObserver
from jarvis.vision.runtime import VisionRuntime, VisionSnapshot

LOGGER = logging.getLogger(__name__)

_HEAD_MODEL_NAME = "blaze_face_full_range.tflite"
_DEFAULT_PERCEPTION_FPS = 10.0
_DEFAULT_OPENCV_THREADS = 1
_TRACK_LOSS_SECONDS = 2.0
_TRACKER_REFERENCE_FPS = 30.0
FramePairTap = Callable[[CapturedFrame, VisionSnapshot], None]
PerceptionFpsProvider = Callable[[], float]


_CAMERA_RETRY_SECONDS = 5.0


def _release_unused_gpu_memory() -> None:
    """Give cached graphics memory back to the game (the models stay loaded)."""

    torch = sys.modules.get("torch")
    try:
        if torch is not None and torch.cuda.is_available():
            torch.cuda.empty_cache()
    except Exception:
        LOGGER.debug("Unused graphics memory could not be released", exc_info=True)


class VisionService:
    """Run one VisionRuntime continuously and expose thread-safe test controls."""

    def __init__(
        self,
        runtime: VisionRuntime,
        *,
        diagnostics: VisionDiagnostics | None = None,
        observer: VisionObserver | None = None,
        evidence_observer: VisionObserver | None = None,
        frame_pair_tap: FramePairTap | None = None,
        frame_pair_tap_max_snapshot_age_seconds: float = 0.15,
        process_timeout_seconds: float = 0.20,
        perception_fps: float = _DEFAULT_PERCEPTION_FPS,
        perception_fps_provider: PerceptionFpsProvider | None = None,
    ) -> None:
        if process_timeout_seconds <= 0:
            raise ValueError("process_timeout_seconds must be positive")
        if frame_pair_tap_max_snapshot_age_seconds <= 0:
            raise ValueError("frame-pair tap snapshot age must be positive")
        if perception_fps <= 0:
            raise ValueError("perception_fps must be positive")
        self.runtime = runtime
        self.diagnostics = diagnostics or VisionDiagnostics()
        self._observer = observer
        self._evidence_observer = evidence_observer
        self._frame_pair_tap = frame_pair_tap
        self._frame_pair_tap_max_snapshot_age_seconds = (
            frame_pair_tap_max_snapshot_age_seconds
        )
        self._process_timeout_seconds = process_timeout_seconds
        self._maximum_perception_fps = perception_fps
        self._perception_fps_provider = perception_fps_provider
        self._minimum_process_interval_seconds = 1.0 / perception_fps
        self._runtime_lock = RLock()
        self._snapshot_lock = RLock()
        self._lifecycle_lock = RLock()
        self._stop_requested = Event()
        self._pause_requested = Event()
        self._pause_program = ""
        # Told True when the camera pauses and False when it works again.
        self.pause_observer: Callable[[bool, str], None] | None = None
        self._thread: Thread | None = None
        self._observer_thread: Thread | None = None
        self._evidence_thread: Thread | None = None
        self._frame_pair_thread: Thread | None = None
        self._latest_snapshot: VisionSnapshot | None = None
        self._evidence_queue: queue.Queue[tuple[CapturedFrame, VisionSnapshot]] = (
            queue.Queue(maxsize=1)
        )

    @property
    def running(self) -> bool:
        thread = self._thread
        return bool(thread is not None and thread.is_alive())

    @property
    def paused(self) -> bool:
        """The camera is off on purpose, until ``resume``."""

        return self._pause_requested.is_set()

    def pause(self, program: str = "") -> None:
        """Switch the camera and all image work off; returns at once."""

        self._pause_program = program
        self._pause_requested.set()

    def resume(self) -> None:
        self._pause_requested.clear()

    def start(self) -> None:
        with self._lifecycle_lock:
            if self.running:
                return
            self._stop_requested.clear()
            self._clear_evidence_queue()
            with self._snapshot_lock:
                self._latest_snapshot = None
            with self._runtime_lock:
                self.runtime.start()
            self.diagnostics.set_running(True)
            self._thread = Thread(
                target=self._run_loop,
                name="jarvis-vision",
                daemon=True,
            )
            self._thread.start()
            if self._frame_pair_tap is not None:
                self._frame_pair_thread = Thread(
                    target=self._frame_pair_loop,
                    name="jarvis-vision-frame-tap",
                    daemon=True,
                )
                self._frame_pair_thread.start()
            if self._observer is not None:
                self._observer_thread = Thread(
                    target=self._observer_loop,
                    name="jarvis-vision-observer",
                    daemon=True,
                )
                self._observer_thread.start()
            if self._evidence_observer is not None:
                self._evidence_thread = Thread(
                    target=self._evidence_observer_loop,
                    name="jarvis-vision-evidence",
                    daemon=True,
                )
                self._evidence_thread.start()

    def stop(self, *, join_timeout_seconds: float = 3.0) -> None:
        if join_timeout_seconds <= 0:
            raise ValueError("join_timeout_seconds must be positive")
        with self._lifecycle_lock:
            thread = self._thread
            frame_pair_thread = self._frame_pair_thread
            observer_thread = self._observer_thread
            evidence_thread = self._evidence_thread
            if thread is None:
                return
            self._stop_requested.set()
        thread.join(timeout=join_timeout_seconds)
        if thread.is_alive():
            raise RuntimeError(
                "vision service did not stop within the shutdown timeout"
            )
        if frame_pair_thread is not None:
            frame_pair_thread.join(timeout=join_timeout_seconds)
            if frame_pair_thread.is_alive():
                raise RuntimeError(
                    "vision frame-pair tap did not stop within the shutdown timeout"
                )
        if observer_thread is not None:
            observer_thread.join(timeout=join_timeout_seconds)
            if observer_thread.is_alive():
                raise RuntimeError(
                    "vision observer did not stop within the shutdown timeout"
                )
        if evidence_thread is not None:
            evidence_thread.join(timeout=join_timeout_seconds)
            if evidence_thread.is_alive():
                raise RuntimeError(
                    "vision evidence observer did not stop within the shutdown timeout"
                )
        with self._lifecycle_lock:
            self._thread = None
            self._frame_pair_thread = None
            self._observer_thread = None
            self._evidence_thread = None
            self._clear_evidence_queue()

    def report(self, *, event_limit: int = 12) -> dict[str, object]:
        report = self.diagnostics.report(event_limit=event_limit)
        report["camera"] = {
            "active_source": self.runtime.active_camera_source_name,
            "available_sources": list(self.runtime.available_camera_sources),
        }
        report["paused"] = self.paused
        if self.paused:
            report["paused_for"] = self._pause_program
        return report

    def switch_camera_source(self, source_name: str) -> dict[str, object]:
        with self._runtime_lock:
            previous = self.runtime.active_camera_source_name
            selected = self.runtime.switch_camera_source(source_name)
        changed = previous != selected
        if changed:
            with self._snapshot_lock:
                self._latest_snapshot = None
            self._clear_evidence_queue()
            self.diagnostics.record_action(
                code="camera_source_changed",
                message=f"Vision camera source changed from {previous!r} to {selected!r}.",
            )
        return {
            "ok": True,
            "changed": changed,
            "previous_source": previous,
            "active_source": selected,
            "available_sources": list(self.runtime.available_camera_sources),
        }

    def lock_only_confirmed_person(self) -> dict[str, object]:
        """Lock only when exactly one currently visible track has confirmed head evidence."""
        with self._runtime_lock:
            candidates = [
                track
                for track in self.runtime.latest_tracks
                if self.runtime.head_lock_eligible(track.track_id)
            ]
            if len(candidates) != 1:
                return {
                    "ok": False,
                    "reason": (
                        "lock requires exactly one head-confirmed visible person; "
                        f"found {len(candidates)}"
                    ),
                }
            track = candidates[0]
            self.runtime.lock(track.track_id)
        self.diagnostics.record_action(
            code="operator_lock_requested",
            message=f"Explicitly locked the only head-confirmed visible track {track.track_id}.",
        )
        return {"ok": True, "track_id": track.track_id, "armed": False}

    def arm_follow(self) -> dict[str, object]:
        with self._runtime_lock:
            self.runtime.arm_follow()
            target = self.runtime.target
            target_id = target.track_id if target is not None else None
        self.diagnostics.record_action(
            code="operator_arm_requested",
            message=f"Explicitly armed follow for target {target_id}.",
        )
        return {"ok": True, "target_id": target_id}

    def disarm_follow(self) -> dict[str, object]:
        with self._runtime_lock:
            self.runtime.disarm_follow()
            target = self.runtime.target
            target_id = target.track_id if target is not None else None
        self.diagnostics.record_action(
            code="operator_disarm_requested",
            message=f"Explicitly disarmed follow for target {target_id}.",
        )
        return {"ok": True, "target_id": target_id}

    def clear_target(self) -> dict[str, object]:
        with self._runtime_lock:
            target = self.runtime.target
            target_id = target.track_id if target is not None else None
            self.runtime.clear_target()
        self.diagnostics.record_action(
            code="operator_clear_requested",
            message=f"Explicitly cleared target {target_id} and disarmed follow.",
        )
        return {"ok": True, "cleared_target_id": target_id}

    def _run_loop(self) -> None:
        try:
            while not self._stop_requested.is_set():
                if self._pause_requested.is_set():
                    self._stay_paused()
                    continue
                cycle_started = time.monotonic()
                with self._runtime_lock:
                    snapshot = self.runtime.process_once(
                        timeout_seconds=self._process_timeout_seconds
                    )
                    frame = self.runtime.latest_frame if snapshot is not None else None
                if snapshot is not None:
                    with self._snapshot_lock:
                        self._latest_snapshot = snapshot
                    self.diagnostics.observe(snapshot)
                    exact_pair = (
                        frame is not None and frame.frame_id == snapshot.frame_id
                    )
                    if exact_pair and self._evidence_observer is not None:
                        self._publish_evidence_pair(frame, snapshot)

                elapsed = time.monotonic() - cycle_started
                minimum_interval = self._current_minimum_process_interval_seconds()
                remaining = minimum_interval - elapsed
                if remaining > 0 and self._stop_requested.wait(remaining):
                    break
        except Exception as exc:
            self.diagnostics.record_error(exc)
            LOGGER.exception("Integrated vision service failed")
        finally:
            try:
                with self._runtime_lock:
                    self.runtime.close()
            except Exception as exc:
                self.diagnostics.record_error(exc)
                LOGGER.exception("Integrated vision shutdown failed")
            finally:
                self.diagnostics.set_running(False)
                self._stop_requested.set()

    def _stay_paused(self) -> None:
        """Camera off until ``resume``; then on again, however long that takes."""

        with self._runtime_lock:
            self.runtime.suspend()
        with self._snapshot_lock:
            self._latest_snapshot = None
        self._clear_evidence_queue()
        _release_unused_gpu_memory()
        self._tell_pause(True)
        reported = False
        while not self._stop_requested.is_set():
            if self._pause_requested.is_set():
                self._stop_requested.wait(0.2)
                continue
            try:
                with self._runtime_lock:
                    self.runtime.start()
            except RuntimeError as exc:
                # Another program may be using the camera now.
                if not reported:
                    LOGGER.warning("Camera cannot return yet; trying again | %s", exc)
                    reported = True
                self._stop_requested.wait(_CAMERA_RETRY_SECONDS)
                continue
            self._tell_pause(False)
            return

    def _tell_pause(self, paused: bool) -> None:
        self.diagnostics.record_action(
            code="vision_paused" if paused else "vision_resumed",
            message=(
                "Vision is paused while a heavy program uses the PC."
                if paused
                else "Vision is working again."
            ),
        )
        if self.pause_observer is not None:
            try:
                self.pause_observer(paused, self._pause_program)
            except Exception:
                LOGGER.exception("Vision pause observer failed")

    def _current_minimum_process_interval_seconds(self) -> float:
        provider = self._perception_fps_provider
        if provider is None:
            return self._minimum_process_interval_seconds
        try:
            requested_fps = float(provider())
        except Exception:
            LOGGER.exception(
                "Adaptive perception rate provider failed; using configured maximum"
            )
            return self._minimum_process_interval_seconds
        if not math.isfinite(requested_fps) or requested_fps <= 0:
            LOGGER.warning(
                "Adaptive perception rate %.3f is invalid; using configured maximum",
                requested_fps,
            )
            return self._minimum_process_interval_seconds
        effective_fps = min(requested_fps, self._maximum_perception_fps)
        return 1.0 / effective_fps

    def _publish_evidence_pair(
        self,
        frame: CapturedFrame,
        snapshot: VisionSnapshot,
    ) -> None:
        if self._evidence_queue.full():
            try:
                self._evidence_queue.get_nowait()
            except queue.Empty:
                pass
        try:
            self._evidence_queue.put_nowait((frame, snapshot))
        except queue.Full:
            pass

    def _clear_evidence_queue(self) -> None:
        while True:
            try:
                self._evidence_queue.get_nowait()
            except queue.Empty:
                return

    def _frame_pair_loop(self) -> None:
        assert self._frame_pair_tap is not None
        last_frame_id: int | None = None
        try:
            while not self._stop_requested.is_set():
                if self._pause_requested.is_set():
                    self._stop_requested.wait(0.1)
                    continue
                frame = self.runtime.latest_camera_frame(
                    after_frame_id=last_frame_id,
                    timeout_seconds=0.05,
                )
                if frame is None:
                    continue
                last_frame_id = frame.frame_id
                snapshot = self._fresh_snapshot_for_frame(frame)
                if snapshot is None:
                    continue
                try:
                    self._frame_pair_tap(frame, snapshot)
                except Exception:
                    LOGGER.exception(
                        "Integrated vision frame-pair tap failed; evidence dropped"
                    )
        except Exception as exc:
            if not self._stop_requested.is_set():
                self.diagnostics.record_error(exc)
                LOGGER.exception("Integrated vision frame-pair tap failed closed")

    def _fresh_snapshot_for_frame(
        self,
        frame: CapturedFrame,
    ) -> VisionSnapshot | None:
        with self._snapshot_lock:
            snapshot = self._latest_snapshot
        if snapshot is None:
            return None
        age = frame.captured_at - snapshot.captured_at
        if age < 0 or age > self._frame_pair_tap_max_snapshot_age_seconds:
            return None
        return snapshot

    def _observer_loop(self) -> None:
        assert self._observer is not None
        last_frame_id: int | None = None
        try:
            while not self._stop_requested.is_set():
                if self._pause_requested.is_set():
                    self._stop_requested.wait(0.1)
                    continue
                frame = self.runtime.latest_camera_frame(
                    after_frame_id=last_frame_id,
                    timeout_seconds=0.05,
                )
                if frame is None:
                    continue
                last_frame_id = frame.frame_id
                with self._snapshot_lock:
                    snapshot = self._latest_snapshot
                if snapshot is not None:
                    self._observer.observe(frame, snapshot)
        except Exception as exc:
            if not self._stop_requested.is_set():
                self.diagnostics.record_error(exc)
                LOGGER.exception("Integrated vision observer failed")
        finally:
            try:
                self._observer.close()
            except Exception as exc:
                self.diagnostics.record_error(exc)
                LOGGER.exception("Integrated vision observer shutdown failed")

    def _evidence_observer_loop(self) -> None:
        assert self._evidence_observer is not None
        try:
            while not self._stop_requested.is_set():
                try:
                    frame, snapshot = self._evidence_queue.get(timeout=0.05)
                except queue.Empty:
                    continue
                self._evidence_observer.observe(frame, snapshot)
        except Exception as exc:
            if not self._stop_requested.is_set():
                self.diagnostics.record_error(exc)
                LOGGER.exception("Integrated vision evidence observer failed closed")
        finally:
            try:
                self._evidence_observer.close()
            except Exception as exc:
                self.diagnostics.record_error(exc)
                LOGGER.exception("Integrated vision evidence observer shutdown failed")


def resolve_blazeface_model_path(configured: str | Path | None = None) -> Path:
    if configured is not None:
        path = Path(configured)
    elif value := os.environ.get("JARVIS_BLAZEFACE_MODEL_PATH"):
        path = Path(value)
    elif local_app_data := os.environ.get("LOCALAPPDATA"):
        path = Path(local_app_data) / "JARVIS" / "models" / _HEAD_MODEL_NAME
    else:
        path = Path.home() / ".jarvis" / "models" / _HEAD_MODEL_NAME

    if not path.is_file():
        raise FileNotFoundError(path)
    return path


def build_default_vision_service(
    *,
    head_model_path: str | Path | None = None,
    evidence_observer: VisionObserver | None = None,
    tracking_observer: VisionObserver | None = None,
    frame_pair_tap: FramePairTap | None = None,
    camera_source: CameraSource | None = None,
    perception_fps: float = _DEFAULT_PERCEPTION_FPS,
    perception_fps_provider: PerceptionFpsProvider | None = None,
    opencv_threads: int = _DEFAULT_OPENCV_THREADS,
) -> VisionService:
    """Compose the benchmark-selected Step 2.5 hardware/runtime stack lazily."""
    if perception_fps <= 0:
        raise ValueError("perception_fps must be positive")
    if opencv_threads < 1:
        raise ValueError("opencv_threads must be at least 1")

    import cv2

    from jarvis.vision.camera import OpenCVCameraSource, SwitchableCameraSource
    from jarvis.vision.composite_observer import CompositeVisionObserver
    from jarvis.vision.detector import RFDetrNanoDetector
    from jarvis.vision.follow import (
        FollowConfig,
        FollowController,
        ZoomConfig,
        ZoomController,
    )
    from jarvis.vision.head_mediapipe import (
        MediaPipeBlazeFaceConfig,
        MediaPipeBlazeFaceDetector,
    )
    from jarvis.vision.observer import OpenCVVisionObserver
    from jarvis.vision.ptz import DuvcPtzConfig, DuvcPtzController, NoopPtzController
    from jarvis.vision.runtime import VisionRuntimeConfig
    from jarvis.vision.targeting import TargetManager
    from jarvis.vision.tracker import OCSORTAdapter, OCSORTConfig

    cv2.setNumThreads(opencv_threads)
    # Roboflow's timestamp mode expresses lost_track_buffer in canonical
    # 30-FPS frame units. JARVIS always passes capture timestamps, so a true
    # two-second continuity budget is 2 * 30 = 60 regardless of perception FPS.
    lost_track_buffer = max(
        1,
        round(_TRACKER_REFERENCE_FPS * _TRACK_LOSS_SECONDS),
    )
    LOGGER.info(
        "Vision runtime scheduling: perception_fps=%.1f opencv_threads=%s "
        "tracker_lost_buffer=%s adaptive=%s",
        perception_fps,
        opencv_threads,
        lost_track_buffer,
        perception_fps_provider is not None,
    )

    model_path = resolve_blazeface_model_path(head_model_path)
    resolved_camera = camera_source or OpenCVCameraSource()

    def build_tracker() -> OCSORTAdapter:
        return OCSORTAdapter(
            OCSORTConfig(
                frame_rate=perception_fps,
                lost_track_buffer=lost_track_buffer,
                minimum_consecutive_frames=2,
                minimum_iou_threshold=-0.30,
                direction_consistency_weight=0.20,
                high_conf_det_threshold=0.40,
                delta_t=2,
            )
        )

    if isinstance(resolved_camera, SwitchableCameraSource):
        ptz = NoopPtzController()
    else:
        ptz = DuvcPtzController(
            DuvcPtzConfig(
                pan_step_fraction=0.025,
                tilt_step_fraction=0.025,
                zoom_step_fraction=0.025,
                zoom_max_fraction=0.50,
                pan_negative_scale=1.25,
                pan_positive_scale=1.75,
            )
        )

    runtime = VisionRuntime(
        camera=resolved_camera,
        detector=RFDetrNanoDetector(),
        tracker=build_tracker(),
        tracker_factory=build_tracker,
        target_manager=TargetManager(lost_timeout_seconds=1.25),
        follow_controller=FollowController(
            FollowConfig(
                horizontal_dead_zone=0.08,
                vertical_dead_zone=0.08,
                gain=2.2,
                max_command=0.65,
                minimum_confidence=0.5,
                desired_x=0.50,
                desired_y=0.40,
            )
        ),
        zoom_controller=ZoomController(
            ZoomConfig(
                desired_body_height=0.56,
                dead_zone=0.08,
                gain=1.4,
                max_command=0.30,
                minimum_confidence=0.5,
            )
        ),
        ptz=ptz,
        head_detector=MediaPipeBlazeFaceDetector(
            MediaPipeBlazeFaceConfig(model_path=model_path)
        ),
        config=VisionRuntimeConfig(
            minimum_ptz_interval_seconds=0.05,
            minimum_zoom_interval_seconds=0.15,
            require_head_for_lock=True,
            required_head_confirmation_frames=3,
            body_fallback_tilt_scale=0.45,
        ),
    )
    preview_observer = (
        OpenCVVisionObserver()
        if os.environ.get("JARVIS_VISION_PREVIEW", "").strip().lower()
        in {"1", "true", "yes", "on"}
        else None
    )
    observers = [
        candidate
        for candidate in (preview_observer, tracking_observer)
        if candidate is not None
    ]
    observer: VisionObserver | None
    if not observers:
        observer = None
    elif len(observers) == 1:
        observer = observers[0]
    else:
        observer = CompositeVisionObserver(observers)

    return VisionService(
        runtime,
        observer=observer,
        evidence_observer=evidence_observer,
        frame_pair_tap=frame_pair_tap,
        perception_fps=perception_fps,
        perception_fps_provider=perception_fps_provider,
    )
