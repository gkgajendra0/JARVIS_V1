"""Optional perspective correction for an off-angle camera view of the TV.

The camera sits to one side of the TV, so the screen is a trapezoid in the
frame. If the four TV-screen corners are calibrated once, each frame is warped
back to a clean rectangle before it reaches the brain, which keeps far-side menu
text readable. With no calibration the raw frame is used unchanged.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

Corner = tuple[float, float]


@dataclass(slots=True, frozen=True)
class TvCalibration:
    """Four TV-screen corners in frame pixels, ordered TL, TR, BR, BL."""

    corners: tuple[Corner, Corner, Corner, Corner]
    width: int = 1280
    height: int = 720

    def __post_init__(self) -> None:
        if len(self.corners) != 4:
            raise ValueError("calibration needs exactly four corners (TL,TR,BR,BL)")
        if self.width <= 0 or self.height <= 0:
            raise ValueError("calibration output size must be positive")

    def warp(self, image: Any) -> Any:
        import cv2
        import numpy as np

        src = np.array(self.corners, dtype="float32")
        dst = np.array(
            [
                [0, 0],
                [self.width - 1, 0],
                [self.width - 1, self.height - 1],
                [0, self.height - 1],
            ],
            dtype="float32",
        )
        matrix = cv2.getPerspectiveTransform(src, dst)
        return cv2.warpPerspective(image, matrix, (self.width, self.height))

    def to_mapping(self) -> dict[str, Any]:
        return {
            "corners": [list(point) for point in self.corners],
            "width": self.width,
            "height": self.height,
        }

    @classmethod
    def from_mapping(cls, data: dict[str, Any]) -> TvCalibration:
        raw = data.get("corners") or []
        corners = tuple((float(p[0]), float(p[1])) for p in raw)
        if len(corners) != 4:
            raise ValueError("calibration file must list four corners")
        return cls(
            corners=corners,  # type: ignore[arg-type]
            width=int(data.get("width", 1280)),
            height=int(data.get("height", 720)),
        )


def load_calibration(path: str | None) -> TvCalibration | None:
    if not path:
        return None
    file = Path(path)
    if not file.exists():
        return None
    data = json.loads(file.read_text(encoding="utf-8"))
    return TvCalibration.from_mapping(data)
