"""Windows OCR adapter: parsing, label matching, failure handling (no Windows needed)."""

from __future__ import annotations

import json
import subprocess
import types

from jarvis.computer.screen_ocr import (
    OcrLine,
    OcrWord,
    WindowsOcr,
    find_text,
    parse,
    text_lines,
)

RAW = json.dumps(
    [
        {
            "t": "Akash Singh Thakur",
            "w": [
                {"t": "Akash", "x": 10, "y": 50, "w": 40, "h": 12},
                {"t": "Singh", "x": 55, "y": 50, "w": 38, "h": 12},
                {"t": "Thakur,", "x": 98, "y": 50, "w": 45, "h": 12},
            ],
        },
        {"t": "File", "w": {"t": "File", "x": 5, "y": 5, "w": 20, "h": 10}},
    ]
)


def test_parse_handles_powershell_single_object_shapes():
    lines = parse(RAW)
    assert [line.text for line in lines] == ["Akash Singh Thakur", "File"]
    assert lines[1].words[0].w == 20
    assert (
        parse(
            json.dumps(
                {"t": "One", "w": [{"t": "One", "x": 1, "y": 2, "w": 3, "h": 4}]}
            )
        )[0].text
        == "One"
    )
    assert parse("") == []


def test_a_multi_word_label_matches_the_union_of_its_words():
    (match,) = find_text(parse(RAW), "akash singh thakur")
    assert (match.left, match.top, match.right, match.bottom) == (10, 50, 143, 62)
    assert match.center == (76.5, 56)


def test_partial_and_absent_labels():
    lines = parse(RAW)
    assert len(find_text(lines, "Singh")) == 1
    assert find_text(lines, "Durgesh") == []
    assert find_text(lines, "") == []


def test_devanagari_text_matches():
    line = OcrLine(
        "आकाश ठाकुर", (OcrWord("आकाश", 0, 0, 30, 10), OcrWord("ठाकुर", 35, 0, 30, 10))
    )
    assert len(find_text([line], "आकाश ठाकुर")) == 1


def test_text_lines_are_top_to_bottom_with_heights():
    assert text_lines(parse(RAW), 100) == ["5%: File", "50%: Akash Singh Thakur"]


def _runner(returncode=0, result=RAW, exc=None, seen=None, stdout="noise"):
    def run(argv, **kwargs):
        if seen is not None:
            seen.append((argv, kwargs))
        if exc is not None:
            raise exc
        if result is not None:
            with open(kwargs["env"]["JARVIS_OCR_OUT"], "w", encoding="utf-8-sig") as f:
                f.write(result)
        return types.SimpleNamespace(returncode=returncode, stdout=stdout)

    return run


def test_the_image_path_goes_through_the_environment_not_the_command():
    seen = []
    lines = WindowsOcr(runner=_runner(seen=seen)).read(r"C:\x\pic.png")
    assert lines and lines[0].text == "Akash Singh Thakur"
    argv, kwargs = seen[0]
    assert argv[0] == "powershell.exe" and r"C:\x\pic.png" not in " ".join(argv)
    assert kwargs["env"]["JARVIS_OCR_IMAGE"] == r"C:\x\pic.png"
    assert kwargs["timeout"] > 0


def test_failures_return_none():
    assert WindowsOcr(runner=_runner(returncode=1)).read("p.png") is None
    assert WindowsOcr(runner=_runner(result="not json")).read("p.png") is None
    assert WindowsOcr(runner=_runner(result="")).read("p.png") is None
    timeout = subprocess.TimeoutExpired("powershell.exe", 8)
    assert WindowsOcr(runner=_runner(exc=timeout)).read("p.png") is None
    assert WindowsOcr(runner=_runner(exc=OSError("missing"))).read("p.png") is None


def test_the_result_comes_from_a_utf8_file_not_the_console(tmp_path):
    """Console output is re-encoded and wrapped by Windows PowerShell; the file is not."""

    seen = []
    long_line = json.dumps(
        [
            {
                "t": "नमस्ते " * 40,
                "w": [{"t": "नमस्ते", "x": i, "y": 1, "w": 5, "h": 5} for i in range(40)],
            }
        ]
    )
    reader = WindowsOcr(
        runner=_runner(result=long_line, stdout="garbage\n{", seen=seen)
    )
    lines = reader.read("p.png")
    assert lines and lines[0].words[0].text == "नमस्ते" and len(lines[0].words) == 40
    out = seen[0][1]["env"]["JARVIS_OCR_OUT"]
    assert "JARVIS_OCR_OUT" in seen[0][0][-1]
    import os

    assert not os.path.exists(out)
