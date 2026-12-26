"""Structured operational logging with readable console and bounded JSONL."""

from __future__ import annotations

import atexit
import logging
import os
import queue
import threading
import time
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any

import structlog

from jarvis.observability.context import current_correlation
from jarvis.observability.redaction import redact_event_dict

_MAX_BYTES = 25 * 1024 * 1024
_BACKUP_COUNT = 4


def default_jsonl_log_path() -> Path:
    if os.name == "nt":
        base = Path(
            os.environ.get(
                "LOCALAPPDATA",
                str(Path.home() / "AppData" / "Local"),
            )
        )
    else:
        base = Path(
            os.environ.get(
                "XDG_STATE_HOME",
                str(Path.home() / ".local" / "state"),
            )
        )
    return base / "JARVIS" / "logs" / "jarvis.jsonl"


def _add_correlation(
    _logger: Any,
    _method_name: str,
    event_dict: dict[str, Any],
) -> dict[str, Any]:
    for key, value in current_correlation().as_dict().items():
        event_dict.setdefault(key, value)
    return event_dict


def _redact(
    _logger: Any,
    _method_name: str,
    event_dict: dict[str, Any],
) -> dict[str, Any]:
    return redact_event_dict(event_dict)


class ConsoleHandler(logging.StreamHandler):
    """Writes to the console window from its own thread.

    The console is another program: while a game uses the processor it can keep
    a writer waiting. On the audio loop that was up to 1.3 s in which JARVIS
    heard nothing (owner PC, 26 Dec 2026).
    """

    def __init__(self) -> None:
        super().__init__()
        self._lines: queue.Queue[str] = queue.Queue(maxsize=5_000)
        self._writer: threading.Thread | None = None
        atexit.register(self.flush)

    def emit(self, record: logging.LogRecord) -> None:
        try:
            self._lines.put_nowait(self.format(record))
        except queue.Full:
            return  # the log file still has it
        except Exception:  # noqa: BLE001 - logging must never raise
            self.handleError(record)
            return
        if self._writer is None or not self._writer.is_alive():
            self._writer = threading.Thread(
                target=self._write, name="jarvis-console", daemon=True
            )
            self._writer.start()

    def _write(self) -> None:
        while True:
            line = self._lines.get()
            try:
                self.stream.write(line + self.terminator)
                self.stream.flush()
            except (OSError, ValueError):
                pass  # the window was closed
            finally:
                self._lines.task_done()

    def flush(self) -> None:
        lines = getattr(self, "_lines", None)
        deadline = time.monotonic() + 1.0
        while (
            lines is not None and lines.unfinished_tasks and time.monotonic() < deadline
        ):
            time.sleep(0.01)


class RepeatedWarningFilter(logging.Filter):
    """The audio library repeats one warning hundreds of times: once a minute."""

    def __init__(self) -> None:
        super().__init__()
        self._shown = float("-inf")
        self._hidden = 0

    def filter(self, record: logging.LogRecord) -> bool:
        if record.name != "livekit" or not str(record.msg).startswith("AudioMixer"):
            return True
        now = time.monotonic()
        if now - self._shown < 60.0:
            self._hidden += 1
            return False
        if self._hidden:
            record.msg = f"{record.msg} ({self._hidden} more since the last one)"
        self._shown, self._hidden = now, 0
        return True


def configure_structured_logging(
    level: str = "INFO",
    *,
    jsonl_path: str | Path | None = None,
) -> Path | None:
    shared = [
        structlog.contextvars.merge_contextvars,
        structlog.stdlib.add_log_level,
        structlog.stdlib.add_logger_name,
        structlog.processors.TimeStamper(fmt="iso", utc=True),
        _add_correlation,
        structlog.processors.StackInfoRenderer(),
        structlog.processors.format_exc_info,
        _redact,
    ]
    structlog.configure(
        processors=[
            *shared,
            structlog.stdlib.ProcessorFormatter.wrap_for_formatter,
        ],
        wrapper_class=structlog.stdlib.BoundLogger,
        logger_factory=structlog.stdlib.LoggerFactory(),
        cache_logger_on_first_use=True,
    )

    console = ConsoleHandler()
    console.addFilter(RepeatedWarningFilter())
    console.setFormatter(
        structlog.stdlib.ProcessorFormatter(
            processor=structlog.dev.ConsoleRenderer(colors=False),
            foreign_pre_chain=shared,
        )
    )
    root = logging.getLogger()
    root.handlers.clear()
    root.setLevel(str(level).upper())
    root.addHandler(console)

    target = Path(jsonl_path).expanduser() if jsonl_path else default_jsonl_log_path()
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        file_handler = RotatingFileHandler(
            target,
            maxBytes=_MAX_BYTES,
            backupCount=_BACKUP_COUNT,
            encoding="utf-8",
        )
        file_handler.setFormatter(
            structlog.stdlib.ProcessorFormatter(
                processor=structlog.processors.JSONRenderer(
                    sort_keys=True,
                    ensure_ascii=False,
                    default=str,
                ),
                foreign_pre_chain=shared,
            )
        )
        root.addHandler(file_handler)
    except OSError as exc:
        root.warning("JARVIS structured log file unavailable: %s", exc)
        return None

    logging.captureWarnings(True)
    return target


def get_logger(name: str | None = None) -> structlog.stdlib.BoundLogger:
    return structlog.get_logger(name)
