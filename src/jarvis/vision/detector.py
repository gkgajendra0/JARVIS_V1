"""Object-detection boundary and RF-DETR Nano adapter."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

import cv2
import numpy as np

from jarvis.vision.camera import CapturedFrame
from jarvis.vision.models import BoundingBox, Detection

DuplicateSuppressor = Callable[
    [np.ndarray, np.ndarray, float],
    tuple[np.ndarray, np.ndarray],
]


ImagePreparer = Callable[[np.ndarray], object]


class ObjectDetector(Protocol):
    def detect(self, frame: CapturedFrame) -> list[Detection]: ...


@dataclass(frozen=True, slots=True)
class RFDetrNanoConfig:
    device: str = "cuda"
    # ByteTrack is designed to recover established tracks from low-confidence
    # detections. Keep detector recall broad and let the tracker decide whether a
    # candidate may recover an existing track or create a new one.
    threshold: float = 0.10
    dtype: str = "bfloat16"
    person_class_id: int = 1
    duplicate_ios_threshold: float = 0.98

    def __post_init__(self) -> None:
        if not 0 <= self.threshold <= 1:
            raise ValueError("threshold must be in [0, 1]")
        if self.person_class_id < 0:
            raise ValueError("person_class_id must be non-negative")
        if not 0 <= self.duplicate_ios_threshold <= 1:
            raise ValueError("duplicate_ios_threshold must be in [0, 1]")


def build_device_image_preparer(device: str) -> ImagePreparer:
    """Convert an RGB frame to RF-DETR's input tensor on ``device``.

    Given a NumPy image, ``rfdetr.predict`` converts and range-checks the whole
    camera frame on the CPU (about 6.2 million values at 1080p) and only then moves
    it to the GPU, where it is resized to the model resolution. Handing it a tensor
    that is already on the device skips that CPU work. The pixels, their scaling and
    the resize are unchanged, so detection quality is not traded away.
    """
    import torch

    # A tensor divisor on the device forces true division. PyTorch may otherwise
    # multiply by 1/255, which can round 255 to just above 1.0 and be rejected.
    scale = torch.tensor(255.0, dtype=torch.float32, device=device)

    def prepare(rgb: np.ndarray) -> object:
        pixels = torch.from_numpy(rgb).to(device)
        return pixels.permute(2, 0, 1).contiguous().to(torch.float32) / scale

    return prepare


class RFDetrNanoDetector:
    """Translate RF-DETR Nano outputs into canonical JARVIS detections."""

    def __init__(
        self,
        config: RFDetrNanoConfig | None = None,
        *,
        model_factory: Callable[..., object] | None = None,
        duplicate_suppressor: DuplicateSuppressor | None = None,
        image_preparer: ImagePreparer | None = None,
    ) -> None:
        self.config = config or RFDetrNanoConfig()
        if model_factory is None:
            from rfdetr import RFDETRNano

            model_factory = RFDETRNano
            if image_preparer is None and self.config.device.startswith("cuda"):
                image_preparer = build_device_image_preparer(self.config.device)
        self._image_preparer = image_preparer

        self._duplicate_suppressor = (
            duplicate_suppressor or self._supervision_ios_suppressor
        )
        self._model = model_factory(device=self.config.device)
        inference = getattr(self._model, "inference", None)
        if inference is not None:
            inference(
                compile=False,
                inplace=True,
                dtype=self.config.dtype,
            )

    def detect(self, frame: CapturedFrame) -> list[Detection]:
        rgb = cv2.cvtColor(frame.image, cv2.COLOR_BGR2RGB)
        image = rgb if self._image_preparer is None else self._image_preparer(rgb)
        raw = self._model.predict(
            image,
            threshold=self.config.threshold,
            include_source_image=False,
        )

        class_ids = np.asarray(raw.class_id)
        confidences = np.asarray(raw.confidence)
        boxes = np.asarray(raw.xyxy)

        person_mask = class_ids == self.config.person_class_id
        person_boxes = boxes[person_mask]
        person_confidences = confidences[person_mask]
        person_boxes, person_confidences = self._duplicate_suppressor(
            person_boxes,
            person_confidences,
            self.config.duplicate_ios_threshold,
        )

        detections: list[Detection] = []
        for box, confidence in zip(
            person_boxes,
            person_confidences,
            strict=True,
        ):
            normalized = self._normalize_box(
                box, width=frame.width, height=frame.height
            )
            if normalized is None:
                continue
            detections.append(
                Detection(
                    category="person",
                    confidence=float(confidence),
                    bounds=normalized,
                    frame_id=frame.frame_id,
                    observed_at=frame.captured_at,
                )
            )
        return detections

    @staticmethod
    def _supervision_ios_suppressor(
        boxes: np.ndarray,
        confidences: np.ndarray,
        threshold: float,
    ) -> tuple[np.ndarray, np.ndarray]:
        if len(boxes) < 2:
            return boxes, confidences

        import supervision as sv

        predictions = np.column_stack((boxes, confidences)).astype(
            np.float32,
            copy=False,
        )
        keep = sv.box_non_max_suppression(
            predictions=predictions,
            iou_threshold=threshold,
            overlap_metric=sv.OverlapMetric.IOS,
        )
        return boxes[keep], confidences[keep]

    @staticmethod
    def _normalize_box(
        box: np.ndarray,
        *,
        width: int,
        height: int,
    ) -> BoundingBox | None:
        left, top, right, bottom = (float(value) for value in box)
        left = max(0.0, min(float(width), left)) / width
        right = max(0.0, min(float(width), right)) / width
        top = max(0.0, min(float(height), top)) / height
        bottom = max(0.0, min(float(height), bottom)) / height
        if left >= right or top >= bottom:
            return None
        return BoundingBox(left=left, top=top, right=right, bottom=bottom)
