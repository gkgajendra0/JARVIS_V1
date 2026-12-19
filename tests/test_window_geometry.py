"""Bound-window rectangle in the engine's screenshot frame (fails closed)."""

from jarvis.computer.window_geometry import (
    NativeLayout,
    Rect,
    WindowGeometry,
    frame_rect,
    native_to_frame,
)

# Owner PC shape: a 3440x1440 ultrawide; the engine frame fits 1366x768.
ULTRAWIDE = Rect(0, 0, 3440, 1440)
FRAME = (1366, 572)


def test_window_maps_into_the_scaled_frame():
    layout = NativeLayout(Rect(344, 144, 1720, 864), ULTRAWIDE, ULTRAWIDE)
    rect = frame_rect(layout, *FRAME)
    assert rect is not None
    assert round(rect.left) == 137 and round(rect.top) == 57
    assert round(rect.right) == 683 and round(rect.bottom) == 343


def test_the_desktop_whose_shape_matches_the_frame_is_used():
    # A second (laptop) screen makes the virtual desktop wider; the frame
    # shows the primary monitor only, which the aspect ratio identifies.
    virtual = Rect(-1920, 0, 3440, 1440)
    layout = NativeLayout(Rect(0, 0, 1720, 1440), virtual, ULTRAWIDE)
    rect = frame_rect(layout, *FRAME)
    assert rect is not None and round(rect.right) == 683


def test_no_matching_desktop_means_no_rectangle():
    layout = NativeLayout(
        Rect(0, 0, 800, 600), Rect(0, 0, 1000, 1000), Rect(0, 0, 900, 900)
    )
    assert frame_rect(layout, *FRAME) is None


def test_offscreen_or_tiny_windows_are_refused():
    layout = NativeLayout(Rect(5000, 5000, 5100, 5100), ULTRAWIDE, ULTRAWIDE)
    assert frame_rect(layout, *FRAME) is None


def test_native_points_map_like_the_window():
    layout = NativeLayout(Rect(0, 0, 10, 10), ULTRAWIDE, ULTRAWIDE)
    x, y = native_to_frame(layout, 1720, 720, *FRAME)
    assert round(x) == 683 and round(y) == 286


def test_errors_and_missing_titles_fail_closed():
    def broken(pid, title):
        raise OSError("no access")

    assert WindowGeometry(native=broken).rect(1, "Notepad", *FRAME) is None
    assert WindowGeometry(native=lambda p, t: None).rect(1, "Notepad", *FRAME) is None
    assert WindowGeometry(native=lambda p, t: 1 / 0).rect(1, "", *FRAME) is None
