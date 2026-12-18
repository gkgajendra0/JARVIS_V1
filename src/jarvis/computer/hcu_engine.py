"""Microsoft Hybrid Computer Use (HCU) as a JARVIS desktop execution engine.

HCU runs one persistent per-user daemon (Go core plus a native Windows UIA3
provider built on FlaUI) behind an ACL-protected AF_UNIX socket. JARVIS talks
to it through the unmodified upstream Python SDK vendored at the pinned
revision (``jarvis.third_party.hcu_sdk``) using the records format, so this
module never parses model text.

What HCU guarantees and JARVIS relies on:

* refs (``aN``/``wN``/``rN``) are short-lived capabilities resolved against
  live canonical state before input; a replaced target fails as ``stale_ref``
  before any input is sent;
* every act call carries a request id; a repeat within one daemon instance
  returns the stored result with ``replayed: true`` and never re-sends input;
* errors report ``input_emitted``; a lost connection after input raises
  ``TransportEffectUnknown`` instead of claiming that nothing happened.

JARVIS sends exactly one input step per act call. Batching is avoided on
purpose: the core captures an observation between batched actions and that
observation can supersede the refs of later actions, leaving an earlier part
of the batch executed and the rest refused. One step per call keeps every
refusal unambiguous ("this step sent no input").
"""

from __future__ import annotations

import os
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

from jarvis.computer.desktop_engine import (
    DesktopEngineError,
    EngineActResult,
    EngineElement,
    EngineObservation,
    EngineRead,
    EngineSearch,
    EngineWindow,
)
from jarvis.third_party import hcu_sdk as hcu

ENGINE_ENV = "JARVIS_HANDS_DESKTOP_ENGINE"
HCU_BIN_ENV = "JARVIS_HCU_BIN"
HCU_SOCKET_ENV = "JARVIS_HCU_SOCKET"
HCU_SESSION = "jarvis-hands"
_CALL_TIMEOUT_SECONDS = 30.0
_START_TIMEOUT_SECONDS = 20.0


def engine_selected() -> bool:
    return os.environ.get(ENGINE_ENV, "").strip().lower() == "hcu"


def default_socket_path() -> str:
    # Per-user temporary directory; the daemon creates the socket directory
    # with a DACL limited to the current user, SYSTEM and Administrators.
    # Windows AF_UNIX paths are limited to 107 UTF-8 bytes.
    return str(Path(tempfile.gettempdir()) / "jhcu" / "d.sock")


def _element(raw: Any) -> EngineElement:
    states = raw.get("states") if isinstance(raw, dict) else None
    actions = raw.get("actions") if isinstance(raw, dict) else None
    return EngineElement(
        ref=str(raw.get("ref") or ""),
        role=str(raw.get("role") or ""),
        name=str(raw.get("name") or ""),
        value=str(raw.get("value") or ""),
        description=str(raw.get("description") or ""),
        states={str(k): str(v) for k, v in (states or {}).items()},
        actions=tuple(str(item) for item in (actions or ())),
        parent=str(raw.get("parent") or ""),
        depth=int(raw.get("depth") or 0),
    )


def _evidence(record: Any) -> dict[str, Any]:
    evidence = record.get("evidence") if isinstance(record, dict) else None
    return dict(evidence) if isinstance(evidence, dict) else {}


def _timing(record: Any) -> dict[str, int]:
    timing = record.get("timing_ms") if isinstance(record, dict) else None
    if not isinstance(timing, dict):
        return {}
    return {str(k): int(v) for k, v in timing.items() if isinstance(v, int | float)}


def _translate(exc: BaseException, *, mutation: bool) -> DesktopEngineError:
    if isinstance(exc, hcu.HcuError):
        record = exc.record if isinstance(exc.record, dict) else {}
        evidence = _evidence(record)
        emitted: bool | None = bool(exc.input_emitted)
        if evidence.get("effect_unknown") or evidence.get("mutation_unknown"):
            emitted = None if not emitted else True
        return DesktopEngineError(
            str(exc.code or "runtime_error"),
            exc.message or str(exc),
            input_emitted=emitted if mutation else False,
            completed=exc.completed,
            requested=exc.requested,
            evidence=evidence,
        )
    if isinstance(exc, hcu.TransportEffectUnknown):
        return DesktopEngineError(
            "effect_unknown",
            str(exc),
            input_emitted=None if mutation else False,
        )
    if isinstance(exc, hcu.DaemonUnavailable):
        return DesktopEngineError("engine_unavailable", str(exc), input_emitted=False)
    if isinstance(exc, hcu.TransportClosed | ConnectionError | OSError):
        return DesktopEngineError(
            "engine_unavailable",
            str(exc),
            input_emitted=None if mutation else False,
        )
    return DesktopEngineError(
        "engine_error", str(exc), input_emitted=None if mutation else False
    )


class HcuDesktopEngine:
    """Thread-safe adapter over one HCU daemon session."""

    name = "hcu"

    def __init__(
        self,
        *,
        binary: str | None = None,
        socket_path: str | None = None,
        session: str = HCU_SESSION,
        transport_factory=None,
        starter=None,
    ) -> None:
        self._binary = binary or os.environ.get(HCU_BIN_ENV, "").strip()
        self._socket = (
            socket_path
            or os.environ.get(HCU_SOCKET_ENV, "").strip()
            or default_socket_path()
        )
        self._session = session
        self._transport_factory = transport_factory
        self._starter = starter or self._start_daemon
        self._lock = threading.RLock()
        self._desktop: hcu.Desktop | None = None
        self._transport: Any = None
        self._started_ms: float | None = None

    # -- lifecycle ---------------------------------------------------------

    def _start_daemon(self) -> None:
        if not self._binary:
            raise DesktopEngineError(
                "engine_unavailable",
                f"{HCU_BIN_ENV} does not name the HCU computer-use executable",
            )
        if not Path(self._binary).is_file():
            raise DesktopEngineError(
                "engine_unavailable", "the configured HCU executable does not exist"
            )
        Path(self._socket).parent.parent.mkdir(parents=True, exist_ok=True)
        options: dict[str, Any] = {}
        if os.name == "nt":
            options["creationflags"] = subprocess.CREATE_NO_WINDOW
        result = subprocess.run(
            [self._binary, "daemon", "start", "--socket", self._socket],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            timeout=_START_TIMEOUT_SECONDS,
            check=False,
            **options,
        )
        if result.returncode:
            detail = result.stderr.decode("utf-8", "replace").strip()[:400]
            raise DesktopEngineError(
                "engine_unavailable",
                f"HCU daemon start failed (exit {result.returncode}): {detail}",
            )

    def _connect(self) -> hcu.Desktop:
        if self._desktop is not None:
            return self._desktop
        started = time.perf_counter()
        if self._transport_factory is not None:
            transport = self._transport_factory()
        else:
            self._starter()
            transport = hcu.SocketTransport(
                path=self._socket,
                session=self._session,
                timeout=_CALL_TIMEOUT_SECONDS,
                start=False,
            )
        self._transport = transport
        self._desktop = hcu.Desktop(transport, retries=1)
        self._started_ms = (time.perf_counter() - started) * 1000
        return self._desktop

    @property
    def instance_id(self) -> str:
        hello = getattr(self._transport, "hello", None)
        if isinstance(hello, dict):
            return str(hello.get("instance_id") or "")
        return ""

    def close(self) -> None:
        with self._lock:
            if self._desktop is not None:
                try:
                    self._desktop.close()
                finally:
                    self._desktop = None
                    self._transport = None

    def diagnostics(self) -> dict[str, Any]:
        return {
            "engine": self.name,
            "connected": self._desktop is not None,
            "instance_id": self.instance_id,
            "connect_ms": round(self._started_ms, 1)
            if self._started_ms is not None
            else None,
        }

    # -- calls -------------------------------------------------------------

    def _call(self, tool: str, args: dict[str, Any], *, request_id=None):
        mutation = args.get("mode") == "act"
        with self._lock:
            try:
                desktop = self._connect()
                try:
                    return desktop.call(tool, args, request_id=request_id)
                except hcu.DaemonUnavailable:
                    # Raised before the request was sent: the daemon stopped
                    # (idle timeout, restart). Start it again and retry once.
                    self._desktop = None
                    self._transport = None
                    desktop = self._connect()
                    return desktop.call(tool, args, request_id=request_id)
            except DesktopEngineError:
                raise
            except Exception as exc:
                if isinstance(
                    exc,
                    hcu.TransportClosed
                    | hcu.TransportEffectUnknown
                    | hcu.DaemonUnavailable
                    | OSError,
                ):
                    # Rebuild the connection next time; the daemon owns state.
                    self._desktop = None
                    self._transport = None
                raise _translate(exc, mutation=mutation) from exc

    def windows(self) -> tuple[EngineWindow, ...]:
        record = self._call("AX", {"mode": "apps"})
        out = []
        for raw in record.get("windows") or ():
            out.append(
                EngineWindow(
                    ref=str(raw.get("ref") or ""),
                    title=str(raw.get("title") or ""),
                    app=str(raw.get("app") or ""),
                    app_ref=str(raw.get("app_ref") or ""),
                    pid=None,
                    active=bool(raw.get("active")),
                )
            )
        return tuple(item for item in out if item.ref)

    def _window_from(self, record: Any, window_ref: str) -> EngineWindow | None:
        window = record.get("window") or {}
        app = record.get("app") or {}
        if not window and not app:
            return None
        pid = app.get("pid")
        return EngineWindow(
            ref=str(window.get("ref") or window_ref),
            title=str(window.get("title") or ""),
            app=str(app.get("name") or ""),
            app_ref=str(app.get("ref") or ""),
            pid=int(pid) if isinstance(pid, int) and pid > 0 else None,
            active=bool(window.get("active")),
        )

    def observe(self, window_ref: str) -> EngineObservation:
        record = self._call("AX", {"mode": "observe", "window_ref": window_ref})
        evidence = _evidence(record)
        return EngineObservation(
            window=self._window_from(record, window_ref),
            elements=tuple(_element(raw) for raw in record.get("elements") or ()),
            snapshot_id=str(record.get("snapshot_id") or ""),
            coverage_complete=evidence.get("coverage") != "partial"
            and evidence.get("tree_complete") is not False,
            timing_ms=_timing(record),
        )

    def find(
        self, window_ref: str, query: dict[str, str], *, limit: int
    ) -> EngineSearch:
        args = {
            "mode": "find",
            "window_ref": window_ref,
            "query": dict(query),
            "limit": max(1, min(int(limit), 50)),
        }
        record = self._call("AX", args)
        evidence = _evidence(record)
        page = record.get("page") or {}
        matches = tuple(_element(raw) for raw in record.get("matches") or ())
        total = int(page.get("total") or len(matches))
        complete = (
            evidence.get("coverage") != "partial"
            and not page.get("next_cursor")
            and evidence.get("target_resolution") != "incomplete"
        )
        return EngineSearch(matches, total, complete, _timing(record))

    def read(self, refs: tuple[str, ...]) -> tuple[EngineRead, ...]:
        record = self._call("AX", {"mode": "read", "refs": list(refs)})
        out = []
        for raw in record.get("read") or ():
            element = raw.get("element")
            out.append(
                EngineRead(
                    ref=str(raw.get("ref") or ""),
                    ok=bool(raw.get("ok")),
                    element=_element(element) if isinstance(element, dict) else None,
                    code=str(raw.get("code") or ""),
                )
            )
        return tuple(out)

    def read_text(self, ref: str, *, limit: int) -> str:
        record = self._call(
            "AX",
            {
                "mode": "observe",
                "read_text": {"field": "value", "limit": max(1, min(limit, 4000))},
                "root": ref,
            },
        )
        page = _evidence(record).get("text_page")
        if isinstance(page, dict) and isinstance(page.get("text"), str):
            return page["text"]
        return str(record.get("text") or "")

    def act(
        self, window_ref: str, action: dict[str, Any], *, request_id: str
    ) -> EngineActResult:
        args: dict[str, Any] = {
            "mode": "act",
            "actions": [dict(action)],
            "observe": "none",
        }
        if window_ref and not action.get("ref"):
            args["window_ref"] = window_ref
        record = self._call("AX", args, request_id=request_id)
        return EngineActResult(
            input_emitted=bool(record.get("input_emitted")),
            evidence=_evidence(record),
            timing_ms=_timing(record),
            replayed=bool(record.get("replayed")),
        )
