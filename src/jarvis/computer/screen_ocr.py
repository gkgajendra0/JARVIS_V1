"""Text and exact word positions in a picture, from Windows' built-in OCR.

Picture-based clicks are only as precise as the model's pointing. Most things
a person asks to click carry text (a chat name, a menu item, a button label,
a file name), and Windows already ships an OCR engine that returns every word
with its pixel rectangle. Snapping a click to the recognised text of its label
makes it exact in any application.

The engine is reached through Windows PowerShell 5.1 (part of Windows), so no
package is installed into JARVIS. The image path is passed in an environment
variable, never in the command text. The result is written to a UTF-8 file
named in another environment variable, never read from the console: Windows
PowerShell re-encodes console output to the OEM code page and wraps long
lines, which corrupted the JSON for windows with a lot of text (owner run,
20 Dec). Every call has a deadline; any failure returns ``None`` and the
caller falls back to zoom-and-point.
"""

from __future__ import annotations

import json
import logging
import os
import platform
import re
import subprocess
import tempfile
import time
import unicodedata
from collections.abc import Callable, Sequence
from dataclasses import dataclass

LOGGER = logging.getLogger(__name__)

_TIMEOUT_SECONDS = 8.0
_MAX_LINES = 400

_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$null = [Windows.Storage.StorageFile,Windows.Storage,ContentType=WindowsRuntime]
$null = [Windows.Media.Ocr.OcrEngine,Windows.Foundation,ContentType=WindowsRuntime]
$null = [Windows.Graphics.Imaging.BitmapDecoder,Windows.Graphics,ContentType=WindowsRuntime]
$asTask = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
  $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and
  $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' })[0]
function Await($op, [Type]$type) {
  $task = $asTask.MakeGenericMethod($type).Invoke($null, @($op))
  $null = $task.Wait(-1)
  $task.Result
}
$file = Await ([Windows.Storage.StorageFile]::GetFileFromPathAsync($env:JARVIS_OCR_IMAGE)) ([Windows.Storage.StorageFile])
$stream = Await ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
$decoder = Await ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
$bitmap = Await ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
$engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
if ($null -eq $engine) { throw 'no OCR language available' }
$result = Await ($engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
$lines = @(foreach ($line in $result.Lines) {
  [pscustomobject]@{ t = $line.Text; w = @(foreach ($word in $line.Words) {
    $r = $word.BoundingRect
    [pscustomobject]@{ t = $word.Text; x = $r.X; y = $r.Y; w = $r.Width; h = $r.Height } }) } })
$json = ConvertTo-Json -Compress -Depth 5 -InputObject $lines
[System.IO.File]::WriteAllText($env:JARVIS_OCR_OUT, $json, (New-Object System.Text.UTF8Encoding $false))
"""


@dataclass(frozen=True, slots=True)
class OcrWord:
    text: str
    x: float
    y: float
    w: float
    h: float


@dataclass(frozen=True, slots=True)
class OcrLine:
    text: str
    words: tuple[OcrWord, ...]

    @property
    def top(self) -> float:
        return min((word.y for word in self.words), default=0.0)


@dataclass(frozen=True, slots=True)
class TextMatch:
    """Where a label's words were found, in picture pixels."""

    left: float
    top: float
    right: float
    bottom: float
    line: str

    @property
    def center(self) -> tuple[float, float]:
        return (self.left + self.right) / 2, (self.top + self.bottom) / 2


def parse(raw: str) -> list[OcrLine]:
    data = json.loads(raw or "[]")
    if isinstance(data, dict):
        data = [data]
    lines: list[OcrLine] = []
    for item in data if isinstance(data, list) else ():
        if not isinstance(item, dict):
            continue
        words_raw = item.get("w") or []
        if isinstance(words_raw, dict):
            words_raw = [words_raw]
        words = tuple(
            OcrWord(
                str(word.get("t") or ""),
                float(word.get("x") or 0),
                float(word.get("y") or 0),
                float(word.get("w") or 0),
                float(word.get("h") or 0),
            )
            for word in words_raw
            if isinstance(word, dict) and str(word.get("t") or "").strip()
        )
        if words:
            lines.append(OcrLine(str(item.get("t") or ""), words))
        if len(lines) >= _MAX_LINES:
            break
    return lines


class WindowsOcr:
    """``read(image_path)`` -> lines with word rectangles, or None."""

    def __init__(
        self, runner: Callable[..., subprocess.CompletedProcess] | None = None
    ):
        self._run = runner or subprocess.run

    def read(self, image_path: str) -> list[OcrLine] | None:
        started = time.perf_counter()
        handle, out_path = tempfile.mkstemp(prefix="jarvis-ocr-", suffix=".json")
        os.close(handle)
        env = {
            **os.environ,
            "JARVIS_OCR_IMAGE": str(image_path),
            "JARVIS_OCR_OUT": out_path,
        }
        try:
            done = self._run(
                [
                    "powershell.exe",
                    "-NoProfile",
                    "-NonInteractive",
                    "-ExecutionPolicy",
                    "Bypass",
                    "-Command",
                    _SCRIPT,
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=_TIMEOUT_SECONDS,
                env=env,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            if done.returncode != 0:
                LOGGER.info(
                    "Screen text recognition unavailable | exit=%s", done.returncode
                )
                return None
            with open(out_path, encoding="utf-8-sig") as result:
                raw = result.read()
            if not raw.strip():
                LOGGER.info("Screen text recognition failed | error=empty_result")
                return None
            lines = parse(raw)
        except json.JSONDecodeError as exc:
            LOGGER.info(
                "Screen text recognition failed | error=JSONDecodeError | chars=%s | at=%s",
                len(exc.doc or ""),
                exc.pos,
            )
            return None
        except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
            LOGGER.info("Screen text recognition failed | error=%s", type(exc).__name__)
            return None
        finally:
            try:
                os.remove(out_path)
            except OSError:
                pass
        LOGGER.info(
            "Screen text recognised | lines=%s | elapsed_ms=%.0f",
            len(lines),
            (time.perf_counter() - started) * 1000,
        )
        return lines


def default_reader() -> WindowsOcr | None:
    return WindowsOcr() if platform.system() == "Windows" else None


# -- matching a label to recognised text ----------------------------------------

_SPLIT = re.compile(r"[^\w]+", re.UNICODE)


def _norm(text: str) -> list[str]:
    folded = unicodedata.normalize("NFKC", str(text or "")).casefold()
    return [part for part in _SPLIT.split(folded) if part]


def find_text(lines: Sequence[OcrLine], label: str) -> list[TextMatch]:
    """Every place where all of ``label``'s words appear in order in one line."""

    wanted = _norm(label)
    if not wanted:
        return []
    matches: list[TextMatch] = []
    for line in lines:
        tokens: list[tuple[str, OcrWord]] = [
            (token, word) for word in line.words for token in _norm(word.text)
        ]
        names = [token for token, _ in tokens]
        for start in range(len(names) - len(wanted) + 1):
            if names[start : start + len(wanted)] != wanted:
                continue
            boxes = [word for _, word in tokens[start : start + len(wanted)]]
            matches.append(
                TextMatch(
                    min(b.x for b in boxes),
                    min(b.y for b in boxes),
                    max(b.x + b.w for b in boxes),
                    max(b.y + b.h for b in boxes),
                    line.text,
                )
            )
    return matches


def text_lines(
    lines: Sequence[OcrLine], height: float, *, limit: int = 60
) -> list[str]:
    """Readable lines, top to bottom, with their height in % of the picture."""

    out: list[str] = []
    for line in sorted(lines, key=lambda item: (item.top, item.words[0].x)):
        if height > 0:
            out.append(f"{round(100 * line.top / height)}%: {line.text[:80]}")
        else:
            out.append(line.text[:80])
        if len(out) >= limit:
            break
    return out
