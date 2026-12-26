from __future__ import annotations

import numpy as np
import pytest

from jarvis.tv.calibration import TvCalibration, load_calibration


def test_mapping_roundtrip():
    calib = TvCalibration(
        corners=((0, 0), (100, 0), (100, 80), (0, 80)), width=200, height=160
    )
    again = TvCalibration.from_mapping(calib.to_mapping())
    assert again.corners == calib.corners
    assert again.width == 200
    assert again.height == 160


def test_warp_outputs_requested_rectangle():
    image = np.zeros((480, 640, 3), dtype="uint8")
    calib = TvCalibration(
        corners=((10, 10), (600, 20), (620, 460), (5, 470)), width=320, height=240
    )
    out = calib.warp(image)
    assert out.shape[0] == 240
    assert out.shape[1] == 320


def test_requires_four_corners():
    with pytest.raises(ValueError):
        TvCalibration(corners=((0, 0), (1, 1)))  # type: ignore[arg-type]


def test_load_missing_returns_none(tmp_path):
    assert load_calibration("") is None
    assert load_calibration(str(tmp_path / "nope.json")) is None


def test_load_reads_file(tmp_path):
    path = tmp_path / "calib.json"
    path.write_text(
        '{"corners": [[0,0],[100,0],[100,80],[0,80]], "width": 320, "height": 240}',
        encoding="utf-8",
    )
    calib = load_calibration(str(path))
    assert calib is not None
    assert calib.width == 320
    assert len(calib.corners) == 4
