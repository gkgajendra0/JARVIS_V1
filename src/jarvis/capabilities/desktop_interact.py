"""Governed generic desktop interaction through a desktop execution engine.

One request is one step: discover windows, observe or search a bound window,
read a control, or perform exactly one input action. The capability runtime
applies Authority, the one-use permit, the execution lease and auditing before
``execute`` runs. This executor adds what only it can check at action time:

* the bound window still exists with the same engine app identity, and its
  process is still the process (image path and creation time) that was bound;
* the target control is read live before input; its role and name decide the
  safety rules (no blocked commands such as send/delete/save, no typing into
  password fields, line breaks only into documents);
* each input step carries a deterministic request id, so a duplicate dispatch
  is answered from the engine's replay cache instead of sending input again;
* the reported effect is honest: ``none`` only when the engine guarantees no
  input was sent, ``unknown`` otherwise; a success is ``state``-verified only
  when an independent read shows the requested state, else ``delivered``.

There is no application-specific logic here.
"""

from __future__ import annotations

import concurrent.futures
import hashlib
import logging
import re
import secrets
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from jarvis.authority.types import ActionAttributes, ActionScope
from jarvis.capabilities.execution import PreparedCapability
from jarvis.capabilities.models import (
    CapabilityDescriptor,
    CapabilityKind,
    CapabilityRequest,
    CapabilityResult,
    CapabilityStatus,
)
from jarvis.computer.desktop_engine import (
    DesktopEngine,
    DesktopEngineError,
    EngineElement,
    EngineWindow,
)
from jarvis.computer.window_identity import ProcessIdentity, process_identity

OPERATION = "desktop_interact"
CAPABILITY_KEY = "windows:desktop.interact"

LOGGER = logging.getLogger(__name__)

READ_ACTIONS = frozenset({"list_windows", "observe", "find", "read", "wait", "look"})
INPUT_ACTIONS = frozenset(
    {
        "click",
        "type",
        "replace_text",
        "select_text",
        "scroll",
        "press_keys",
        "click_point",
    }
)
# A picture of the window answers one click: older pictures are not trusted.
LOOK_MAX_AGE_SECONDS = 45.0
_POINT_MARGIN = 2.0
# Zoom-and-point: a square of this share of the window's smaller side.
_REFINE_SHARE = 1 / 3
_REFINE_MIN_SIDE = 60.0
WINDOW_ACTIONS = frozenset({"activate"})
ACTIONS = READ_ACTIONS | INPUT_ACTIONS | WINDOW_ACTIONS

MAX_TEXT = 2_000
MAX_QUERY = 200
MAX_CONTROLS = 100
MAX_READ_TEXT = 4_000
_WAIT_TIMEOUT_MS = 8_000

# Commands that persist, send or delete run only after the owner confirms that
# exact step (Windows Hello, or a spoken yes in hands-free mode): the
# capability marks them ``owner_confirmation`` and Authority requires fresh
# consent. Payments, sign-in, security, settings, installs and power stay
# outside this capability whatever the owner says.
CONSEQUENTIAL_CONTROL_TERMS = {
    "save": "persistent_write",
    "print": "persistent_write",
    "download": "persistent_write",
    "send": "external_side_effect",
    "submit": "external_side_effect",
    "post": "external_side_effect",
    "publish": "external_side_effect",
    "share": "external_side_effect",
    "reply": "external_side_effect",
    "upload": "external_side_effect",
    "tweet": "external_side_effect",
    "delete": "destructive",
    "remove": "destructive",
    "erase": "destructive",
}
BLOCKED_CONTROL_TERMS = (
    "pay",
    "purchase",
    "buy",
    "checkout",
    "install",
    "uninstall",
    "sign in",
    "sign out",
    "log in",
    "log out",
    "password",
    "permission",
    "security",
    "settings",
    "reset",
    "format",
    "shut down",
    "restart",
)
CONSEQUENCES = frozenset(CONSEQUENTIAL_CONTROL_TERMS.values())

_MODIFIERS = {"CTRL", "SHIFT", "ALT"}
_MOUSE_MODES = frozenset({"click", "right_click", "hover"})
_NAVIGATION_KEYS = {
    "UP",
    "DOWN",
    "LEFT",
    "RIGHT",
    "HOME",
    "END",
    "PAGEUP",
    "PAGEDOWN",
    "PAGE_UP",
    "PAGE_DOWN",
    "TAB",
    "BACKSPACE",
    "DELETE",
    "ESCAPE",
    "SPACE",
}
# Ctrl chords limited to editing and in-app navigation. Enter is excluded
# everywhere: in many applications it submits or sends.
_CTRL_KEYS = {
    "A",
    "C",
    "X",
    "V",
    "Z",
    "Y",
    "HOME",
    "END",
    "LEFT",
    "RIGHT",
    "S",  # save: consequential, confirmed first
    "P",  # print: consequential, confirmed first
    "F",  # find / search box: owner run 20 Dec (WhatsApp search refused)
    "K",  # quick search in chat and browser apps
    "L",  # address or search bar
    # Tabs and windows (owner bench 24 Dec 2026): nothing is sent, saved or
    # deleted. CTRL+W can close a document with unsaved work, so it is
    # confirmed first like CTRL+S.
    "T",
    "W",
    "N",
    "TAB",
}
# Spellings models use for the same keys.
_KEY_ALIASES = {
    "CONTROL": "CTRL",
    "ESC": "ESCAPE",
    "DEL": "DELETE",
    "PGUP": "PAGEUP",
    "PGDN": "PAGEDOWN",
    "ARROWUP": "UP",
    "ARROWDOWN": "DOWN",
    "ARROWLEFT": "LEFT",
    "ARROWRIGHT": "RIGHT",
}
# Keys whose effect is consequential in general: Enter may submit or send.
_KEY_CONSEQUENCES = {
    ("ENTER",): "external_side_effect",
    ("SHIFT", "ENTER"): "external_side_effect",
    ("CTRL", "ENTER"): "external_side_effect",
    ("CTRL", "S"): "persistent_write",
    ("CTRL", "P"): "persistent_write",
    ("CTRL", "W"): "destructive",
}
_SINGLE_CHARACTER = re.compile(r"^[A-Z0-9]$")
_PASSWORD_ROLES = {"password", "password text", "secure text field"}
_TEXT_ROLES = {"textbox", "document", "text area"}
_INPUT_ROLES = {"textbox", "document", "text area", "searchbox", "combobox", "edit"}
_ITEM_ROLES = {
    "listitem",
    "treeitem",
    "dataitem",
    "tab",
    "tabitem",
    "link",
    "hyperlink",
    "button",
    "menuitem",
    "checkbox",
    "radiobutton",
    "splitbutton",
}


def _control_tier(item) -> int:
    if item.role in _INPUT_ROLES:
        return 0
    if item.role in _ITEM_ROLES:
        return 1
    return 2


# Controls whose presence means Enter (a typed line break) may submit.
SUBMIT_TERMS = ("send", "submit", "post", "reply", "comment", "publish", "tweet")


def normalize_keys(value: object) -> tuple[str, ...]:
    """Validate one chord against the editing/navigation allowlist."""

    raw = str(value or "").strip()
    if not raw or len(raw) > 40:
        raise ValueError("keys must be one short chord such as CTRL+A")
    parts = tuple(
        _KEY_ALIASES.get(key, key)
        for key in (part.strip().upper().replace(" ", "") for part in raw.split("+"))
    )
    if not all(parts) or len(parts) > 3 or len(set(parts)) != len(parts):
        raise ValueError("keys must be one chord such as CTRL+A")
    *modifiers, key = parts
    if any(item not in _MODIFIERS for item in modifiers):
        raise ValueError("only CTRL, SHIFT and ALT may modify a key")
    if "ALT" in modifiers:
        raise ValueError("ALT chords are not available here")
    if "CTRL" in modifiers:
        if key not in _CTRL_KEYS and key != "ENTER":
            raise ValueError(f"CTRL+{key} is not an editing or navigation chord")
        return parts
    if (
        key in _NAVIGATION_KEYS
        or key == "ENTER"
        or (not modifiers and _SINGLE_CHARACTER.match(key) is not None)
    ):
        return parts
    raise ValueError(
        f"{raw} is not an allowed editing or navigation key; to enter words use "
        "action=type with text"
    )


def _named(term: str, label: str) -> bool:
    return re.search(r"(?<![a-z])" + re.escape(term) + r"(?![a-z])", label) is not None


def blocked_control(element: EngineElement) -> str:
    """The never-allowed term named by a control, or an empty string."""

    label = " ".join(
        part for part in (element.name, element.description) if part
    ).casefold()
    for term in BLOCKED_CONTROL_TERMS:
        if _named(term, label):
            return term
    return ""


# How serious each consequence is (more serious needs more authorization).
_RANK = {"": 0, "persistent_write": 1, "external_side_effect": 2, "destructive": 3}


def control_consequence(name: str, description: str = "") -> str:
    """``blocked``, a consequence attribute name, or "" for an ordinary control."""

    element = EngineElement(ref="r1", role="", name=name, description=description)
    if blocked_control(element):
        return "blocked"
    label = " ".join(part for part in (name, description) if part).casefold()
    # The most serious consequence named wins (delete over save, for example).
    found = {
        kind
        for term, kind in CONSEQUENTIAL_CONTROL_TERMS.items()
        if _named(term, label)
    }
    for kind in ("destructive", "external_side_effect", "persistent_write"):
        if kind in found:
            return kind
    return ""


def key_consequence(parts: tuple[str, ...]) -> str:
    return _KEY_CONSEQUENCES.get(tuple(parts), "")


def _ref(value: object, *, prefix: str = "r") -> str:
    text = str(value or "").strip()
    if not re.fullmatch(prefix + r"[1-9][0-9]{0,8}", text):
        raise ValueError(f"expected an observed {prefix}N reference")
    return text


def _bounded_text(value: object, *, field: str, limit: int) -> str:
    if not isinstance(value, str) or not value or len(value) > limit:
        raise ValueError(f"{field} must be 1 to {limit} characters")
    if "\x00" in value:
        raise ValueError(f"{field} contains a NUL character")
    return value


def _binding(value: object) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise TypeError("a bound window is required")
    window_ref = _ref(value.get("window_ref"), prefix="w")
    app_ref = str(value.get("app_ref") or "")
    if app_ref and not re.fullmatch(r"a[1-9][0-9]{0,8}", app_ref):
        raise ValueError("invalid app reference")
    process = value.get("process")
    if process is not None and not isinstance(process, dict):
        raise ValueError("invalid process identity")
    return {
        "window_ref": window_ref,
        "app_ref": app_ref,
        "title": str(value.get("title") or "")[:200],
        "app": str(value.get("app") or "")[:120],
        "app_id": str(value.get("app_id") or "")[:400],
        "display_name": str(value.get("display_name") or "")[:120],
        "process": dict(process) if isinstance(process, dict) else None,
        "engine_instance": str(value.get("engine_instance") or ""),
    }


def _normal_text(value: str) -> str:
    return value.replace("\r\n", "\n").replace("\r", "\n")


class DesktopInteractExecutor:
    """Execute one governed step through the configured desktop engine."""

    capability_key = CAPABILITY_KEY
    operations = (OPERATION,)

    def __init__(
        self,
        engine_factory: Callable[[], DesktopEngine],
        *,
        identity_lookup: Callable[..., ProcessIdentity | None] = process_identity,
        execution_enabled: bool = True,
        geometry: Any = "default",
        clock: Callable[[], float] = time.monotonic,
        ocr: Any = "default",
        settle_seconds: float = 0.6,
    ) -> None:
        self._engine_factory = engine_factory
        self._identity_lookup = identity_lookup
        if geometry == "default":
            from jarvis.computer.window_geometry import default_geometry

            geometry = default_geometry()
        self._geometry = geometry
        self._clock = clock
        self._looks: dict[str, _Look] = {}
        if ocr == "default":
            from jarvis.computer.screen_ocr import default_reader

            ocr = default_reader()
        self._ocr = ocr
        self._ocr_pool: concurrent.futures.ThreadPoolExecutor | None = None
        self._settle = settle_seconds
        self._engine: DesktopEngine | None = None
        self._engine_lock = threading.Lock()
        self.descriptor = CapabilityDescriptor.create(
            capability_id="desktop.interact",
            source_id="windows",
            kind=CapabilityKind.STRUCTURED_AUTOMATION,
            name="Governed Generic Desktop Interaction",
            description=(
                "One observed, bounded accessibility step in a bound application "
                "window through a persistent desktop execution engine."
            ),
            operations=self.operations,
            metadata={
                "backend": "desktop execution engine (Microsoft HCU)",
                "raw_shell": False,
                "browser_control": False,
                "one_step_per_request": True,
            },
            execution_enabled=bool(execution_enabled),
        )

    @property
    def engine(self) -> DesktopEngine:
        with self._engine_lock:
            if self._engine is None:
                self._engine = self._engine_factory()
            return self._engine

    def close(self) -> None:
        with self._engine_lock:
            if self._engine is not None:
                self._engine.close()
                self._engine = None

    # -- prepare -----------------------------------------------------------

    def prepare(self, request: CapabilityRequest) -> PreparedCapability:
        if request.operation != OPERATION:
            raise ValueError("unsupported desktop interaction operation")
        params = request.parameters
        action = str(params.get("action") or "")
        if action not in ACTIONS:
            raise ValueError("unsupported desktop action")
        step: dict[str, Any] = {"action": action}
        binding: dict[str, Any] | None = None
        if action != "list_windows":
            binding = _binding(params.get("binding"))
        if (
            action in {"read", "click", "replace_text", "select_text", "scroll"}
            or action in {"type", "press_keys"}
            and params.get("ref")
        ):
            step["ref"] = _ref(params.get("ref"))
        if action == "find":
            query = _bounded_text(params.get("query"), field="query", limit=MAX_QUERY)
            step["query"] = query
            role = str(params.get("role") or "").strip()
            if role:
                step["role"] = role[:40]
        if action in {"type", "replace_text"}:
            step["text"] = _bounded_text(
                params.get("text"), field="text", limit=MAX_TEXT
            )
            origin = str(params.get("text_origin") or "dictated")
            if origin not in {"dictated", "generated"}:
                raise ValueError("text_origin must be dictated or generated")
            step["text_origin"] = origin
            step["newline_safe"] = params.get("newline_safe") is True
        if action == "select_text":
            step["text"] = _bounded_text(
                params.get("text"), field="text", limit=MAX_QUERY
            )
        consequence = ""
        if action == "press_keys":
            step["keys"] = list(normalize_keys(params.get("keys")))
            consequence = key_consequence(tuple(step["keys"]))
            if step["keys"] == ["ENTER"] and params.get("enter_safe") is True:
                # A plain Enter is a line break: where a complete observation of
                # the window shows no send-like control (the newline_safe rule,
                # plus enough controls to trust it), it submits a search or an
                # address, not a message (owner bench 24 Dec 2026).
                consequence = ""
                step["enter_safe"] = True
        if action == "click_point":
            # A picture-based click names what it clicks; the name decides the
            # consequence exactly as for an observed control.
            target_name = str(params.get("target_name") or "").strip()[:160]
            if not target_name:
                raise ValueError("say what is being clicked (label)")
            consequence = control_consequence(target_name)
            if consequence == "blocked":
                raise ValueError(
                    f"{target_name!r} is outside interactive desktop control"
                )
            step["target_name"] = target_name
            mouse = str(params.get("mouse") or "click")
            if mouse not in _MOUSE_MODES:
                raise ValueError("mouse must be click, right_click or hover")
            if mouse != "click":
                # A context menu or hover reveals options; it does not act.
                step["mouse"] = mouse
                consequence = ""
            if params.get("unverified") is True and mouse == "click":
                # Nothing on screen identifies the target: the owner decides
                # (review 25 Dec: a label alone never proves what is clicked).
                step["unverified"] = True
                consequence = consequence or "external_side_effect"
            step["point"] = list(_point(params.get("point")))
            step["look_id"] = str(params.get("look_id") or "")[:64]
            if not re.fullmatch(r"[a-f0-9]{8,64}", step["look_id"]):
                raise ValueError("a picture-based click needs a current look")
        if action == "click":
            # The voice layer passes the observed control's name; the executor
            # re-reads the live control and refuses if its consequence differs.
            target_name = str(params.get("target_name") or "")[:160]
            consequence = control_consequence(target_name)
            if consequence == "blocked":
                raise ValueError(
                    f"{target_name!r} is outside interactive desktop control"
                )
            step["target_name"] = target_name
        if consequence:
            step["consequence"] = consequence
        if action == "scroll":
            direction = str(params.get("direction") or "")
            if direction not in {"up", "down", "left", "right"}:
                raise ValueError("scroll needs a direction")
            step["direction"] = direction
        if action == "wait":
            step["text"] = _bounded_text(
                params.get("text"), field="wait text", limit=MAX_QUERY
            )
        step_key = str(params.get("step_key") or "")
        if action in INPUT_ACTIONS | WINDOW_ACTIONS and not re.fullmatch(
            r"[A-Za-z0-9:_-]{8,120}", step_key
        ):
            raise ValueError("an input step requires its stable step key")
        mutating = action in INPUT_ACTIONS | WINDOW_ACTIONS
        target_label = (
            (binding or {}).get("display_name") or (binding or {}).get("app") or ""
        )
        return PreparedCapability(
            request=request,
            target={
                "strategy": "desktop_engine",
                "action": action,
                "app": target_label,
                **(
                    {"window_ref": binding["window_ref"], "app_ref": binding["app_ref"]}
                    if binding
                    else {}
                ),
                **({"ref": step["ref"]} if "ref" in step else {}),
                **(
                    {"owner_confirmation": True, "consequence": consequence}
                    if consequence
                    else {}
                ),
            },
            parameters={"step": dict(step), "binding": binding},
            material_summary=_summary(action, step, target_label),
            attributes=ActionAttributes(
                private_read=True,
                reversible_local_change=mutating and not consequence,
                persistent_write=consequence == "persistent_write",
                external_side_effect=consequence == "external_side_effect",
                destructive=consequence == "destructive",
                scope=ActionScope.LIMITED,
            ),
            execution_payload={
                "step": step,
                "binding": binding,
                "step_key": step_key,
            },
        )

    # -- execute -----------------------------------------------------------

    def _result(
        self,
        prepared: PreparedCapability,
        status: CapabilityStatus,
        started: float,
        data: dict[str, Any],
        reason: str = "",
    ) -> CapabilityResult:
        return CapabilityResult(
            status=status,
            capability_key=self.capability_key,
            operation=prepared.request.operation,
            data=data,
            reason=reason,
            elapsed_ms=(time.monotonic() - started) * 1000,
            provenance=("desktop engine accessibility execution",),
        )

    def _failure(
        self,
        prepared: PreparedCapability,
        started: float,
        code: str,
        reason: str,
        *,
        effect: str = "none",
        extra: dict[str, Any] | None = None,
    ) -> CapabilityResult:
        return self._result(
            prepared,
            CapabilityStatus.FAILED,
            started,
            {
                "desktop": {"code": code, **(extra or {})},
                "effect": effect,
                "input_emitted": {"none": False, "unknown": None}.get(effect, True),
                "verification_passed": False,
            },
            reason,
        )

    def execute(self, prepared: PreparedCapability) -> CapabilityResult:
        started = time.monotonic()
        payload = prepared.execution_payload
        step = dict(payload["step"])
        binding = payload["binding"]
        action = step["action"]
        try:
            engine = self.engine
            if action == "list_windows":
                windows = engine.windows()
                return self._result(
                    prepared,
                    CapabilityStatus.SUCCEEDED,
                    started,
                    {
                        "desktop": {
                            "action": action,
                            "windows": [_window_payload(w) for w in windows][:30],
                            "engine_instance": engine.instance_id,
                        },
                        "effect": "none",
                        "verification_passed": True,
                    },
                )
            window = self._revalidate_window(engine, binding)
            if action == "look":
                return self._look(prepared, started, engine, binding, window)
            if action == "click_point":
                return self._click_point(
                    prepared, started, engine, binding, window, step
                )
            if action == "observe":
                return self._observe(prepared, started, engine, binding, window)
            if action == "find":
                return self._find(prepared, started, engine, binding, step)
            if action == "read":
                return self._read(prepared, started, engine, step)
            if action == "wait":
                return self._wait(prepared, started, engine, binding, step)
            return self._input(prepared, started, engine, binding, window, step)
        except DesktopEngineError as exc:
            return self._failure(
                prepared,
                started,
                exc.code,
                exc.message,
                effect="none" if action in READ_ACTIONS else exc.effect,
                extra={
                    k: v
                    for k, v in {
                        "completed": exc.completed,
                        "requested": exc.requested,
                    }.items()
                    if v is not None
                },
            )

    def _revalidate_window(
        self, engine: DesktopEngine, binding: dict[str, Any]
    ) -> EngineWindow:
        if (
            binding.get("engine_instance")
            and engine.instance_id
            and binding["engine_instance"] != engine.instance_id
        ):
            raise DesktopEngineError(
                "engine_restarted",
                "the desktop engine restarted; its references are no longer valid",
            )
        windows = {item.ref: item for item in engine.windows()}
        window = windows.get(binding["window_ref"])
        if window is None:
            raise DesktopEngineError(
                "window_gone", "the bound window is no longer open"
            )
        if binding.get("app_ref") and window.app_ref != binding["app_ref"]:
            raise DesktopEngineError(
                "window_changed", "the bound window now belongs to another application"
            )
        return window

    def _check_process(
        self, binding: dict[str, Any], pid: int | None, window: EngineWindow
    ) -> ProcessIdentity | None:
        expected = binding.get("process")
        identity = (
            self._identity_lookup(pid, title=window.title, app=window.app)
            if pid
            else None
        )
        if (
            expected
            and identity is not None
            and (
                int(expected.get("pid") or 0) != identity.pid
                or int(expected.get("created") or 0) != identity.created
            )
        ):
            raise DesktopEngineError(
                "process_changed",
                "the application was closed or restarted since it was bound",
            )
        return identity

    def _observe(self, prepared, started, engine, binding, window):
        observation = engine.observe(binding["window_ref"])
        pid = observation.window.pid if observation.window else None
        identity = self._check_process(binding, pid, observation.window or window)
        actionable = [
            item
            for item in observation.elements
            if item.ref and (item.name or item.value or item.role in _TEXT_ROLES)
        ]
        # Useful controls first (inputs, list entries, buttons ...), each tier
        # in screen order, so a long list is not cut off behind static text.
        actionable.sort(key=_control_tier)
        controls = [item.summary() for item in actionable[:MAX_CONTROLS]]
        roles: dict[str, int] = {}
        for item in actionable:
            roles[item.role] = roles.get(item.role, 0) + 1
        return self._result(
            prepared,
            CapabilityStatus.SUCCEEDED,
            started,
            {
                "desktop": {
                    "action": "observe",
                    "window": _window_payload(window),
                    "pid": pid,
                    "process": identity.payload() if identity else None,
                    "controls": controls,
                    "control_count": len(actionable),
                    "truncated": len(actionable) > MAX_CONTROLS,
                    "role_counts": roles,
                    "accessibility_wake": getattr(engine, "last_wake", ""),
                    "coverage_complete": observation.coverage_complete,
                    "snapshot_id": observation.snapshot_id,
                    "engine_instance": engine.instance_id,
                    "timing_ms": observation.timing_ms,
                },
                "effect": "none",
                "verification_passed": True,
            },
        )

    def _find(self, prepared, started, engine, binding, step):
        query = {"name_contains": step["query"]}
        if step.get("role"):
            query["role"] = step["role"]
        search = engine.find(binding["window_ref"], query, limit=20)
        if not search.matches and "role" not in step:
            search = engine.find(
                binding["window_ref"], {"text_contains": step["query"]}, limit=20
            )
        return self._result(
            prepared,
            CapabilityStatus.SUCCEEDED,
            started,
            {
                "desktop": {
                    "action": "find",
                    "matches": [item.summary() for item in search.matches],
                    "total": search.total,
                    # Partial coverage or paging: absence and uniqueness are
                    # not established by this result.
                    "complete": search.complete,
                    "timing_ms": search.timing_ms,
                },
                "effect": "none",
                "verification_passed": True,
            },
        )

    def _live(self, engine: DesktopEngine, ref: str) -> EngineElement:
        reads = engine.read((ref,))
        if not reads or not reads[0].ok or reads[0].element is None:
            code = reads[0].code if reads else "stale_ref"
            raise DesktopEngineError(
                code or "stale_ref",
                "the observed control is no longer current; observe again",
            )
        return reads[0].element

    def _read(self, prepared, started, engine, step):
        element = self._live(engine, step["ref"])
        # Record values are whitespace-collapsed; the text read is exact.
        text = element.value
        try:
            text = engine.read_text(step["ref"], limit=MAX_READ_TEXT) or text
        except DesktopEngineError:
            pass
        return self._result(
            prepared,
            CapabilityStatus.SUCCEEDED,
            started,
            {
                "desktop": {
                    "action": "read",
                    "element": element.summary(value_chars=0),
                    "text": text[:MAX_READ_TEXT],
                    "truncated": len(text) > MAX_READ_TEXT,
                },
                "effect": "none",
                "verification_passed": True,
            },
        )

    def _wait(self, prepared, started, engine, binding, step):
        engine.act(
            binding["window_ref"],
            {"type": "wait", "text": step["text"], "timeout_ms": _WAIT_TIMEOUT_MS},
            request_id="wait-"
            + hashlib.sha256(repr(time.time()).encode()).hexdigest()[:16],
        )
        return self._result(
            prepared,
            CapabilityStatus.SUCCEEDED,
            started,
            {
                "desktop": {"action": "wait", "text_present": True},
                "effect": "none",
                "verification_passed": True,
            },
        )

    # -- pictures ------------------------------------------------------------

    def _window_rect(self, engine, binding, window):
        """A fresh frame and the bound window's rectangle in it (or None)."""

        screen = engine.screenshot()
        process = binding.get("process") or {}
        rect = (
            self._geometry.rect(
                process.get("pid"), window.title, screen.width, screen.height
            )
            if self._geometry is not None
            else None
        )
        return screen, rect

    def _capture(self, engine, binding, region, *, window_rect, frame, refined=False):
        """Zoom ``region`` of the current frame and start reading its text."""

        zoom = engine.zoom(region.as_tuple())
        # Random, never derived from the clock: Windows' monotonic clock ticks
        # at about 15 ms, and two pictures in one tick must still differ.
        look_id = secrets.token_hex(8)
        reading = None
        if self._ocr is not None:
            if self._ocr_pool is None:
                self._ocr_pool = concurrent.futures.ThreadPoolExecutor(
                    max_workers=1, thread_name_prefix="jarvis-screen-ocr"
                )
            reading = self._ocr_pool.submit(self._ocr.read, zoom.image)
        look = _Look(
            look_id,
            zoom,
            window_rect,
            self._clock(),
            (frame.width, frame.height),
            refined=refined,
            reading=reading,
        )
        self._looks[binding["window_ref"]] = look
        return look

    @staticmethod
    def _text(look, wait: float = 3.0):
        if look.reading is None:
            return None
        try:
            return look.reading.result(timeout=wait)
        except Exception:  # noqa: BLE001 - unread text only disables snapping
            return None

    def _picture_payload(self, look, window, engine) -> dict[str, Any]:
        from jarvis.computer.screen_ocr import text_lines

        lines = self._text(look)
        return {
            "look_id": look.look_id,
            "image": look.zoom.image,
            "image_width": look.zoom.width,
            "image_height": look.zoom.height,
            "text_lines": text_lines(lines, look.zoom.height) if lines else [],
            "text_read": lines is not None,
            "window": _window_payload(window),
            "engine_instance": engine.instance_id,
        }

    def _look(self, prepared, started, engine, binding, window):
        if not window.active:
            return self._failure(
                prepared,
                started,
                "not_in_front",
                f"{window.title or 'the window'} is behind other windows",
            )
        screen, rect = self._window_rect(engine, binding, window)
        if rect is None:
            return self._failure(
                prepared,
                started,
                "geometry_unknown",
                "the window's position on screen could not be verified",
            )
        look = self._capture(engine, binding, rect, window_rect=rect, frame=screen)
        return self._result(
            prepared,
            CapabilityStatus.SUCCEEDED,
            started,
            {
                "desktop": {
                    "action": "look",
                    **self._picture_payload(look, window, engine),
                },
                "effect": "none",
                "verification_passed": True,
            },
        )

    def _click_point(self, prepared, started, engine, binding, window, step):
        from jarvis.computer.screen_ocr import find_text
        from jarvis.computer.window_geometry import Rect

        look = self._looks.get(binding["window_ref"])
        if (
            look is None
            or look.look_id != step["look_id"]
            or self._clock() - look.at > LOOK_MAX_AGE_SECONDS
        ):
            return self._failure(
                prepared,
                started,
                "look_stale",
                "the picture of the window is missing or too old; look again",
            )
        if not window.active:
            return self._failure(
                prepared,
                started,
                "not_in_front",
                f"{window.title or 'the window'} is behind other windows",
            )
        label = step["target_name"]
        y, x = step["point"]
        u = x / 1000.0 * look.zoom.width
        v = y / 1000.0 * look.zoom.height

        snapped_line = [""]  # the whole text line the label was found in

        def snap(candidate, near_u, near_v):
            matches = find_text(self._text(candidate) or (), label)
            if not matches:
                return None
            best = min(
                matches,
                key=lambda m: (m.center[0] - near_u) ** 2 + (m.center[1] - near_v) ** 2,
            )
            LOGGER.info(
                "Picture click snapped to text | candidates=%s | refined=%s",
                len(matches),
                candidate.refined,
            )
            snapped_line[0] = best.line
            return best.center

        snapped = snap(look, u, v)
        if snapped is None and not look.refined:
            # No readable label: enlarge the area around the point and let the
            # model point again (coarse-to-fine), unless text is found there.
            fx, fy = look.zoom.frame_point(u, v)
            side = max(
                _REFINE_MIN_SIDE, min(look.rect.width, look.rect.height) * _REFINE_SHARE
            )
            left = min(max(fx - side / 2, look.rect.left), look.rect.right - side)
            top = min(max(fy - side / 2, look.rect.top), look.rect.bottom - side)
            region = Rect(
                max(left, look.rect.left),
                max(top, look.rect.top),
                min(left + side, look.rect.right),
                min(top + side, look.rect.bottom),
            )
            screen = engine.screenshot()
            refined = self._capture(
                engine,
                binding,
                region,
                window_rect=look.rect,
                frame=screen,
                refined=True,
            )
            ru = (fx - region.left) * refined.zoom.scale_x
            rv = (fy - region.top) * refined.zoom.scale_y
            snapped = snap(refined, ru, rv)
            if snapped is None:
                return self._result(
                    prepared,
                    CapabilityStatus.SUCCEEDED,
                    started,
                    {
                        "desktop": {
                            "action": "click_point",
                            "point_again": True,
                            **self._picture_payload(refined, window, engine),
                        },
                        "effect": "none",
                        "input_emitted": False,
                        "verification_passed": True,
                    },
                )
            look = refined
        if snapped is not None:
            u, v = snapped
        fx, fy = look.zoom.frame_point(u, v)
        if not look.rect.contains(fx, fy, margin=_POINT_MARGIN):
            return self._failure(
                prepared,
                started,
                "outside_window",
                "that point is outside the application window",
            )
        if step.get("mouse", "click") == "click":
            refused = self._check_point_target(
                prepared,
                started,
                engine,
                binding,
                step,
                fx,
                fy,
                snapped is not None,
                snapped_line[0],
            )
            if refused is not None:
                return refused
        request_id = (
            "jarvis-"
            + hashlib.sha256(
                payload_key(prepared.execution_payload["step_key"], step).encode()
            ).hexdigest()[:32]
        )
        # One picture answers one click: the screen changes after it.
        self._looks.pop(binding["window_ref"], None)
        mouse = step.get("mouse", "click")
        acted = (
            engine.click_point(fx, fy, request_id=request_id)
            if mouse == "click"
            else engine.click_point(fx, fy, request_id=request_id, mouse=mouse)
        )
        check: dict[str, Any] = {}
        try:
            # The check: a fresh picture (and its text) after the click, so the
            # model confirms the outcome before reporting success.
            time.sleep(self._settle)
            screen, rect = self._window_rect(engine, binding, window)
            if rect is not None:
                after = self._capture(
                    engine, binding, rect, window_rect=rect, frame=screen
                )
                check = self._picture_payload(after, window, engine)
        except DesktopEngineError:
            check = {}
        return self._result(
            prepared,
            CapabilityStatus.SUCCEEDED,
            started,
            {
                "desktop": {
                    "action": "click_point",
                    "label": label,
                    "snapped_to_text": snapped is not None,
                    "verification": "delivered",
                    "replayed": acted.replayed,
                    "timing_ms": acted.timing_ms,
                    **check,
                },
                "effect": "applied",
                "input_emitted": acted.input_emitted,
                "verification_passed": False,
            },
        )

    def _check_point_target(
        self, prepared, started, engine, binding, step, fx, fy, snapped, line=""
    ):
        """What is really at the point decides, not the label the model gave.

        The window's controls that contain the point are read live: the
        smallest named actionable control is the target. Its consequence may not exceed the
        one that was authorized (otherwise nothing is clicked and the model is
        told the real name, so the step comes back through the owner's yes).
        A point that nothing identifies - no control, no matching text - is
        clicked only as an ``unverified`` step the owner approved.
        """

        authorized = step.get("consequence", "")
        try:
            elements = engine.observe(binding["window_ref"]).elements
        except (DesktopEngineError, AttributeError):
            elements = ()
        containing = [
            e
            for e in elements
            if e.bounds is not None
            and e.bounds[0] <= fx <= e.bounds[0] + e.bounds[2]
            and e.bounds[1] <= fy <= e.bounds[1] + e.bounds[3]
            and (e.name or e.description)
            # Only an actionable control identifies a target; a named pane or
            # group around an unnamed icon proves nothing about the icon.
            and e.role.casefold() in _ITEM_ROLES | _INPUT_ROLES
        ]
        containing.sort(key=lambda e: (e.bounds[2] * e.bounds[3], -e.depth))
        target = containing[0] if containing else None
        if target is not None:
            actual = control_consequence(target.name, target.description)
            if actual == "blocked":
                return self._failure(
                    prepared,
                    started,
                    "blocked_target",
                    f"the control at that point ({target.name!r}) is outside desktop control",
                )
            if _RANK.get(actual, 3) > _RANK.get(authorized, 0):
                return self._failure(
                    prepared,
                    started,
                    "target_mismatch",
                    f"the control at that point is {target.name!r}, not "
                    f"{step.get('target_name')!r}; click it with that label so the "
                    "owner can confirm it",
                )
            return None
        if snapped:
            # No control identifies it: the whole text line the label matched
            # decides (the label "account" inside "Delete account" is a delete).
            actual = control_consequence(line)
            if actual == "blocked":
                return self._failure(
                    prepared,
                    started,
                    "blocked_target",
                    f"the text at that point ({line!r}) is outside desktop control",
                )
            if _RANK.get(actual, 3) > _RANK.get(authorized, 0):
                return self._failure(
                    prepared,
                    started,
                    "target_mismatch",
                    f"the text at that point reads {line!r}, not "
                    f"{step.get('target_name')!r}; click it with that label so the "
                    "owner can confirm it",
                )
            return None
        if step.get("unverified"):
            return None
        return self._failure(
            prepared,
            started,
            "unverified_target",
            "nothing on the screen identifies what is at that point; use a listed "
            "control, or click_point with unverified=true and the owner will be "
            "asked first",
        )

    def _input(self, prepared, started, engine, binding, window, step):
        action = step["action"]
        ref = step.get("ref", "")
        before: EngineElement | None = self._live(engine, ref) if ref else None
        if before is not None and action == "click":
            live = control_consequence(before.name, before.description)
            if live == "blocked":
                return self._failure(
                    prepared,
                    started,
                    "blocked_control",
                    f"{before.name!r} is outside interactive desktop control",
                )
            if live != step.get("consequence", ""):
                # Not the control (or not the consequence) that was authorized.
                return self._failure(
                    prepared,
                    started,
                    "control_changed",
                    "the control is not the one that was authorized; observe again",
                )
        if (
            before is not None
            and action in {"type", "replace_text"}
            and (
                before.role.casefold() in _PASSWORD_ROLES
                or before.states.get("protected") == "true"
            )
        ):
            return self._failure(
                prepared,
                started,
                "protected_field",
                "JARVIS does not type into password or protected fields",
            )
        if (
            action in {"type", "replace_text"}
            and "\n" in _normal_text(step["text"])
            and (
                before is None
                or before.role.casefold() not in _TEXT_ROLES
                or not step.get("newline_safe")
            )
        ):
            return self._failure(
                prepared,
                started,
                "line_break_not_allowed",
                "a line break could submit here; type the lines separately "
                "or ask the user to add line breaks",
            )
        engine_action = _engine_action(step, window)
        request_id = (
            "jarvis-"
            + hashlib.sha256(
                payload_key(prepared.execution_payload["step_key"], step).encode()
            ).hexdigest()[:32]
        )
        acted = engine.act(binding["window_ref"], engine_action, request_id=request_id)
        verification, detail = self._verify(engine, step, before, window)
        data = {
            "desktop": {
                "action": action,
                "ref": ref,
                "verification": verification,
                "replayed": acted.replayed,
                "timing_ms": acted.timing_ms,
                **detail,
            },
            "effect": "applied",
            "input_emitted": acted.input_emitted,
            "verification_passed": verification == "state",
        }
        if action in {"type", "replace_text"}:
            data["desktop"]["text_origin"] = step["text_origin"]
            data["desktop"]["characters"] = len(step["text"])
        if verification == "mismatch":
            return self._result(
                prepared,
                CapabilityStatus.FAILED,
                started,
                {**data, "effect": "unknown"},
                "the input was sent but the expected state was not observed",
            )
        return self._result(prepared, CapabilityStatus.SUCCEEDED, started, data)

    def _verify(self, engine, step, before, window) -> tuple[str, dict[str, Any]]:
        action = step["action"]
        if action == "activate":
            current = {item.ref: item for item in engine.windows()}.get(window.ref)
            return (
                "state" if current is not None and current.active else "delivered"
            ), {}
        if action not in {"type", "replace_text"} or not step.get("ref"):
            return "delivered", {}
        try:
            after = self._live(engine, step["ref"])
        except DesktopEngineError:
            return "delivered", {}
        expected = _normal_text(step["text"])

        def satisfied(actual: str) -> bool:
            if action == "replace_text":
                return actual == expected
            return expected in actual

        # Record values are whitespace-collapsed (HCU), so an exact match on
        # the value is proof, and anything else is decided by the exact text
        # read (TextPattern); a collapsed match alone is only "delivered".
        value = _normal_text(after.value)
        if value and satisfied(value):
            return "state", {}
        try:
            exact = _normal_text(engine.read_text(step["ref"], limit=MAX_READ_TEXT))
        except DesktopEngineError:
            exact = ""
        if exact:
            return ("state" if satisfied(exact) else "mismatch"), {}
        if not value and not (before and before.value):
            # The control exposes no text; nothing to compare.
            return "delivered", {}
        collapsed = " ".join(expected.split())
        if (value == collapsed) if action == "replace_text" else (collapsed in value):
            return "delivered", {}
        return "mismatch", {}


_CONSEQUENCE_WORDS = {
    "persistent_write": "save or print",
    "external_side_effect": "send or submit",
    "destructive": "delete",
}


@dataclass(frozen=True, slots=True)
class _Look:
    look_id: str
    zoom: Any
    rect: Any
    at: float
    frame: tuple[int, int] = (0, 0)
    refined: bool = False
    reading: Any = None


def _point(value: object) -> tuple[int, int]:
    """``[y, x]`` in 0-1000 of the picture, as a list or "y,x" text."""

    if isinstance(value, str):
        value = [part for part in re.split(r"[\s,;]+", value.strip(" []()")) if part]
    if not isinstance(value, list | tuple) or len(value) != 2:
        raise ValueError("point must be [y, x] in 0-1000 of the picture")
    try:
        y, x = (round(float(part)) for part in value)
    except (TypeError, ValueError) as exc:
        raise ValueError("point must be two numbers") from exc
    if not (0 <= y <= 1000 and 0 <= x <= 1000):
        raise ValueError("point must be within 0-1000 of the picture")
    return y, x


def _summary(action: str, step: dict[str, Any], app: str) -> str:
    where = app or "the bound window"
    if step.get("consequence"):
        what = (
            f"press {'+'.join(step['keys'])}"
            if action == "press_keys"
            else f"click {step.get('target_name') or 'the control'!r}"
        )
        return f"{what} in {where} ({_CONSEQUENCE_WORDS[step['consequence']]})"
    return f"Desktop {action} in {where}"


def payload_key(step_key: str, step: dict[str, Any]) -> str:
    return step_key + "|" + repr(sorted(step.items()))


def _window_payload(window: EngineWindow) -> dict[str, Any]:
    return {
        "window_ref": window.ref,
        "title": window.title[:160],
        "app": window.app,
        "app_ref": window.app_ref,
        "active": window.active,
    }


def _engine_action(step: dict[str, Any], window: EngineWindow) -> dict[str, Any]:
    action = step["action"]
    if action == "click":
        return {"type": "click", "ref": step["ref"]}
    if action == "type":
        out = {"type": "type", "text": step["text"]}
        if step.get("ref"):
            out["ref"] = step["ref"]
        return out
    if action == "replace_text":
        return {"type": "set_value", "ref": step["ref"], "value": step["text"]}
    if action == "select_text":
        return {"type": "select", "ref": step["ref"], "text": step["text"]}
    if action == "scroll":
        return {"type": "scroll", "ref": step["ref"], "direction": step["direction"]}
    if action == "press_keys":
        out = {"type": "keypress", "keys": list(step["keys"])}
        if step.get("ref"):
            out["ref"] = step["ref"]
        return out
    if action == "activate":
        return {"type": "activate", "ref": window.ref}
    raise ValueError("unsupported desktop input action")
