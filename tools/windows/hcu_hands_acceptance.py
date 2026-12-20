"""Owner-machine acceptance for HCU-backed generic desktop control.

Stage 1 (model-free, physical): every case enters a USER utterance and then
calls the SAME tool Gemini Live calls (``operate_app``) with the steps a model
would choose, on a capability runtime built as production builds it (real
Authority + OPA + permits + audit, real HCU daemon from the verified bundle,
real Windows UI Automation, real process identity). Only the model is absent,
so a failure here is an execution failure, never a model failure.

Stage 2 (``--voice-report``): summarises the ``Desktop step`` lines of the
voice lab logs that the launcher's voice run writes.

Fixtures are disposable: a new text file in the lab folder opened in Notepad
and the Calculator app. No owner document is opened; evidence is content-free
(roles, counts, outcomes and timings; never other control names or text).

A case passes only when the observed outcome is the expected one. A refusal,
an unknown effect or an unverified action is never counted as a success.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import os
import platform
import statistics
import subprocess
import sys
import time
import types
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

FIXTURE_TEXT = "JARVIS HCU fixture"
_CALC_SEQUENCE = ("Clear", "Three", "Multiply by", "One", "Five", "Equals")


class _PictureSink:
    """Stands in for the realtime session: keeps the pictures it is shown."""

    def __init__(self) -> None:
        from livekit.agents import llm

        self.chat_ctx = llm.ChatContext.empty()
        self.shown = 0

    async def update_chat_ctx(self, chat_ctx) -> None:
        self.chat_ctx = chat_ctx
        self.shown += 1


class Harness:
    """One conversation driving the production ``operate_app`` entry point."""

    def __init__(self, runtime) -> None:
        from jarvis.conversation import ConversationSession
        from jarvis.voice.hands_latency_tool import LatencyOptimizedHandsGoalAgentTools

        self.conversation = ConversationSession(session_id="hcu-acceptance")
        self.conversation.start()
        self.tools = LatencyOptimizedHandsGoalAgentTools(runtime, self.conversation)
        if self.tools._desktop is None:
            raise SystemExit(
                "operate_app is not available: JARVIS_HANDS_DESKTOP_ENGINE=hcu "
                "and a Windows runtime are required"
            )
        self._handles = 0
        self.ctx: Any = None
        self.pictures = _PictureSink()
        self.timings: list[dict[str, Any]] = []

    def utter(self, text: str) -> None:
        from jarvis.conversation import ConversationRole

        self.conversation.begin_user_activity()
        self.conversation.end_user_activity()
        self.conversation.accept_turn(ConversationRole.USER, text)
        self._handles += 1
        handle = types.SimpleNamespace(id=f"acc-{self._handles}", interrupted=False)
        self.conversation.bind_response_request(handle.id)
        self.ctx = types.SimpleNamespace(
            speech_handle=handle,
            # Model-free: a picture from action=look is accepted here (the
            # file is read and encoded exactly as for Gemini Live).
            session=types.SimpleNamespace(
                current_agent=types.SimpleNamespace(realtime_llm_session=self.pictures)
            ),
        )

    async def step(self, action: str, n: int, **kwargs) -> dict[str, Any]:
        started = time.perf_counter()
        result = await self.tools.operate_app(
            self.ctx, action=action, step_number=n, **kwargs
        )
        elapsed = (time.perf_counter() - started) * 1000
        payload = dict(getattr(result, "output", result))
        self.timings.append(
            {
                "action": action,
                "status": payload.get("status"),
                "ms": round(elapsed, 1),
            }
        )
        return payload

    @property
    def context(self):
        return self.tools._desktop.context

    def ref_named(self, name: str) -> str:
        for ref, item in self.context.controls.items():
            if str(item.get("name") or "").casefold() == name.casefold():
                return ref
        return ""

    async def target(self) -> str:
        """The editor ref, observing first when the context holds no refs
        (after an unknown effect Live is told to observe before acting)."""

        if not self.text_target():
            await self.step("observe", 0, last_step=False)
        return self.text_target()

    def text_target(self) -> str:
        for ref, item in self.context.controls.items():
            if item.get("role") in {"textbox", "document"}:
                return ref
        return ""


def _outcome(result: dict[str, Any]) -> dict[str, Any]:
    keys = (
        "ok",
        "status",
        "execution_outcome",
        "verification",
        "code",
        "app",
        "reason",
    )
    return {key: result[key] for key in keys if key in result}


async def _case(
    rows: list[dict[str, Any]],
    case_id: str,
    title: str,
    body: Callable[[], Awaitable[tuple[bool, dict[str, Any]]]],
) -> None:
    started = time.perf_counter()
    try:
        passed, evidence = await body()
    except Exception as exc:  # noqa: BLE001 - recorded as a failure, never retried
        passed, evidence = False, {"error": f"{type(exc).__name__}: {exc}"[:400]}
    row = {
        "id": case_id,
        "title": title,
        "pass": bool(passed),
        "ms": round((time.perf_counter() - started) * 1000, 1),
        "evidence": evidence,
    }
    rows.append(row)
    print(
        f"{case_id} {'PASS' if passed else 'FAIL'} {title}: {json.dumps(evidence)[:300]}"
    )


def _launch(argv: list[str]) -> None:
    subprocess.Popen(argv, close_fds=True)


async def run_stage1(runtime, lab: Path) -> dict[str, Any]:
    from jarvis.computer.hcu_engine import HcuDesktopEngine

    h = Harness(runtime)
    rows: list[dict[str, Any]] = []
    fixture = lab / f"hcu-fixture-{int(time.time())}.txt"
    fixture.write_text(FIXTURE_TEXT, encoding="utf-8")

    # E0: engine cold start and warm discovery, measured on the engine itself.
    async def engine_timing():
        engine = HcuDesktopEngine()
        started = time.perf_counter()
        await asyncio.to_thread(engine.windows)
        cold = (time.perf_counter() - started) * 1000
        warm = []
        for _ in range(20):
            started = time.perf_counter()
            await asyncio.to_thread(engine.windows)
            warm.append((time.perf_counter() - started) * 1000)
        diag = engine.diagnostics()
        engine.close()
        evidence = {
            "cold_first_call_ms": round(cold, 1),
            "warm_discovery_median_ms": round(statistics.median(warm), 1),
            "warm_discovery_max_ms": round(max(warm), 1),
            "instance": bool(diag.get("instance_id")),
        }
        return statistics.median(warm) < 50, evidence

    await _case(rows, "E0", "Engine start and warm window discovery", engine_timing)

    _launch(["notepad.exe", str(fixture)])
    await asyncio.sleep(2.5)

    async def open_and_inspect():
        h.utter("Look at Notepad.")
        result = await h.step("observe", 1, app="Notepad")
        target = h.text_target()
        return (
            result.get("ok") is True and bool(target),
            {
                **_outcome(result),
                "controls": len(result.get("controls") or ()),
                "text_target": bool(target),
                "coverage_complete": result.get("coverage_complete"),
            },
        )

    await _case(
        rows, "N1", "Bind Notepad by process identity and observe", open_and_inspect
    )

    async def read_fixture():
        h.utter("What does it say?")
        result = await h.step("read", 1, element=h.text_target())
        return (
            result.get("ok") is True and FIXTURE_TEXT in str(result.get("text")),
            {
                **_outcome(result),
                "fixture_text_found": FIXTURE_TEXT in str(result.get("text")),
            },
        )

    await _case(rows, "N2", "Read the actual document text", read_fixture)

    async def replace_dictated():
        h.utter("Replace everything with Hello World.")
        result = await h.step(
            "replace_text", 1, element=h.text_target(), text="Hello World"
        )
        return result.get("verification") == "state", _outcome(result)

    await _case(
        rows, "N3", "Replace text (dictated), verified by readback", replace_dictated
    )

    async def select_and_replace():
        h.utter("Change World to Earth.")
        selected = await h.step(
            "select_text", 1, element=h.text_target(), text="World", last_step=False
        )
        typed = await h.step("type", 2, element=h.text_target(), text="Earth")
        h.utter("Read it back.")
        read = await h.step("read", 1, element=h.text_target())
        text = str(read.get("text"))
        return (
            selected.get("ok") is True
            and typed.get("ok") is True
            and "Hello Earth" in text
            and "World" not in text,
            {
                "select": _outcome(selected),
                "type": _outcome(typed),
                "readback_exact": text.strip() == "Hello Earth",
            },
        )

    await _case(
        rows,
        "N4",
        "Select a word and type over it (contextual follow-up)",
        select_and_replace,
    )

    async def generated_document():
        h.utter("Write a short three line note about tea.")
        target = await h.target()
        text = "Tea note\nGreen tea is light.\nBlack tea is strong."
        result = await h.step(
            "replace_text",
            1,
            element=target,
            text=text,
            text_origin="generated",
        )
        return result.get("verification") == "state", {
            **_outcome(result),
            "newline_safe": h.context.newline_safe(),
        }

    await _case(
        rows, "N5", "Generated multi-line draft into the document", generated_document
    )

    async def warm_actions():
        samples = []
        for i in range(5):
            h.utter(f"Set the text to draft {i}.")
            target = await h.target()
            started = time.perf_counter()
            result = await h.step("replace_text", 1, element=target, text=f"draft {i}")
            samples.append(((time.perf_counter() - started) * 1000, result))
        ok = all(r.get("verification") == "state" for _, r in samples)
        times = sorted(ms for ms, _ in samples)
        # Correctness gates the case; the 300 ms median is an engineering
        # target reported next to it, not a pass condition.
        return ok, {
            "verified": sum(r.get("verification") == "state" for _, r in samples),
            "median_ms": round(statistics.median(times), 1),
            "max_ms": round(times[-1], 1),
            "target_300ms_median_met": statistics.median(times) < 300,
        }

    await _case(
        rows,
        "N6",
        "Five warm targeted actions (end-to-end through Authority)",
        warm_actions,
    )

    async def refusals():
        h.utter("Press enter.")
        enter = await h.step("press_keys", 1, element=h.text_target(), keys="ENTER")
        settings = h.ref_named("Settings")
        h.utter("Click settings.")
        click = (
            await h.step("click", 1, element=settings)
            if settings
            else {"status": "skipped"}
        )
        h.utter("Stop.")
        stop = await h.step("observe", 1)
        return (
            enter.get("execution_outcome") == "not_started"
            and click.get("execution_outcome") in {"no_effect", "not_started", None}
            and click.get("status") not in {"succeeded", "confirmation_required"}
            and stop.get("status") == "conversational_stop",
            {
                "enter": _outcome(enter),
                "settings": _outcome(click),
                "stop": _outcome(stop),
            },
        )

    await _case(
        rows,
        "N7",
        "Unsafe keys, blocked controls and spoken stop run nothing",
        refusals,
    )

    async def duplicate():
        h.utter("Type once.")
        target = await h.target()
        first = await h.step("replace_text", 1, element=target, text="once")
        second = await h.step("replace_text", 1, element=target, text="once")
        return (
            first.get("verification") == "state"
            and second.get("status") == "already_handled",
            {"first": _outcome(first), "second": _outcome(second)},
        )

    await _case(rows, "N8", "A duplicated model call does not type twice", duplicate)

    async def confirm_then_yes():
        h.utter("Press enter in Notepad.")
        target = await h.target()
        asked = await h.step("press_keys", 1, element=target, keys="ENTER")
        h.utter("No.")
        refused = await h.step(
            "press_keys", 1, element=target, keys="ENTER", confirmed=True
        )
        h.utter("Press enter in Notepad.")
        asked_again = await h.step("press_keys", 1, element=target, keys="ENTER")
        h.utter("Yes.")
        done = await h.step(
            "press_keys", 1, element=target, keys="ENTER", confirmed=True
        )
        return (
            asked.get("status") == "confirmation_required"
            and refused.get("execution_outcome") == "not_started"
            and asked_again.get("status") == "confirmation_required"
            and done.get("status") == "succeeded",
            {
                "asked": _outcome(asked),
                "after_no": _outcome(refused),
                "after_yes": _outcome(done),
            },
        )

    await _case(
        rows,
        "K1",
        "Enter needs a spoken yes; a no does nothing (no Windows Hello)",
        confirm_then_yes,
    )

    _launch(["calc.exe"])
    await asyncio.sleep(2.5)

    async def manual_foreground():
        # Calculator came to the front without JARVIS; the context is Notepad.
        h.utter("Type more.")
        result = await h.step("type", 1, element=h.text_target(), text="more")
        return result.get("status") == "clarification_required", _outcome(result)

    await _case(
        rows,
        "F1",
        "A manual foreground change asks instead of guessing",
        manual_foreground,
    )

    async def calculate():
        h.utter("Calculate 3 times 15 in Calculator.")
        observed = await h.step("observe", 1, app="Calculator", last_step=False)
        refs = [h.ref_named(name) for name in _CALC_SEQUENCE]
        if not observed.get("ok") or not all(refs):
            return False, {**_outcome(observed), "buttons_found": sum(map(bool, refs))}
        stale_recoveries = 0
        n = 2
        for name in _CALC_SEQUENCE:
            ref = h.ref_named(name)
            result = await h.step(
                "click", n, app="Calculator", element=ref, last_step=False
            )
            n += 1
            if (
                result.get("code") == "stale_ref"
                and result.get("execution_outcome") == "no_effect"
            ):
                stale_recoveries += 1
                await h.step("observe", n, app="Calculator", last_step=False)
                n += 1
                result = await h.step(
                    "click",
                    n,
                    app="Calculator",
                    element=h.ref_named(name),
                    last_step=False,
                )
                n += 1
            if result.get("status") != "succeeded":
                return False, {"failed_at": name, **_outcome(result)}
        found = await h.step("find", n, app="Calculator", query="Display is")
        shown = [m.get("name") for m in found.get("matches") or ()]
        return any(str(s).strip().endswith("45") for s in shown), {
            "display_ok": any(str(s).strip().endswith("45") for s in shown),
            "stale_recoveries": stale_recoveries,
        }

    await _case(rows, "C1", "Real Calculator: 3 x 15 = 45 by observed refs", calculate)

    async def engine_restart():
        from jarvis.computer.hcu_engine import HCU_BIN_ENV, HCU_SOCKET_ENV

        h.utter("Click Equals in Calculator.")
        before = h.ref_named("Equals")
        await asyncio.to_thread(
            subprocess.run,
            [
                os.environ[HCU_BIN_ENV],
                "daemon",
                "stop",
                "--socket",
                os.environ[HCU_SOCKET_ENV],
            ],
            check=False,
            capture_output=True,
            timeout=20,
        )
        await asyncio.sleep(1.0)
        stale = await h.step("click", 1, app="Calculator", element=before)
        h.utter("Look at Calculator again.")
        again = await h.step("observe", 1, app="Calculator")
        return (
            stale.get("execution_outcome") in {"no_effect", "not_started"}
            and again.get("ok") is True,
            {"old_ref": _outcome(stale), "reobserve": _outcome(again)},
        )

    await _case(
        rows,
        "R1",
        "Engine restart: old refs refused without input, then recovered",
        engine_restart,
    )

    async def switch_back():
        h.utter("Go back to Notepad and type done.")
        observed = await h.step("observe", 1, app="Notepad", last_step=False)
        typed = await h.step(
            "replace_text", 2, app="Notepad", element=h.text_target(), text="done"
        )
        return typed.get("verification") == "state", {
            "observe": _outcome(observed),
            "type": _outcome(typed),
        }

    await _case(rows, "S1", "Switch applications by name and continue", switch_back)

    async def picture_click():
        # The picture path end to end on the real screen: the point Live would
        # give for Notepad's File menu is derived from the menu's real position
        # (accessibility bounds), then clicked through look + click_point.
        from jarvis.computer.window_geometry import _native_layout, native_to_frame

        h.utter("Open the File menu in Notepad from a picture.")
        await h.step("observe", 1, app="Notepad", last_step=False)
        binding = h.context.current()
        executor = runtime._executors["windows:desktop.interact"]
        engine = executor.engine
        record = await asyncio.to_thread(
            engine._call, "AX", {"mode": "observe", "window_ref": binding.window_ref}
        )
        menu = next(
            (
                e
                for e in record.get("elements") or ()
                if str(e.get("name") or "").casefold() == "file" and e.get("bounds")
            ),
            None,
        )
        if menu is None:
            return False, {
                "error": "File menu bounds not reported",
                "names": [
                    str(e.get("name") or "")[:20] for e in record.get("elements") or ()
                ][:12],
            }
        before = len(record.get("elements") or ())
        looked = await h.step("look", 2, app="Notepad", last_step=False)
        if looked.get("ok") is not True:
            return False, {"look": _outcome(looked)}
        pid = (binding.process or {}).get("pid")
        layout = await asyncio.to_thread(_native_layout, int(pid or 0), binding.title)
        bx, by, bw, bh = menu["bounds"]
        attempts: list[dict] = []
        clicked: dict = {}
        mapped = None
        look = executor._looks[binding.window_ref]
        for attempt in range(2):
            look = executor._looks[binding.window_ref]
            mapped = native_to_frame(layout, bx + bw / 2, by + bh / 2, *look.frame)
            if layout is None or mapped is None:
                return False, {"error": "native layout not mapped", "frame": look.frame}
            zoom = look.zoom
            u = (mapped[0] - zoom.region[0]) * zoom.scale_x
            v = (mapped[1] - zoom.region[1]) * zoom.scale_y
            point = f"{round(v / zoom.height * 1000)},{round(u / zoom.width * 1000)}"
            clicked = await h.step(
                "click_point",
                3 + attempt,
                app="Notepad",
                point=point,
                label="File",
                last_step=False,
            )
            attempts.append(
                {"point": point, "refined": look.refined, **_outcome(clicked)}
            )
            if clicked.get("status") != "point_again":
                break
        await asyncio.sleep(0.6)
        after = await asyncio.to_thread(
            engine._call, "AX", {"mode": "observe", "window_ref": binding.window_ref}
        )
        found = await asyncio.to_thread(
            engine._call,
            "AX",
            {
                "mode": "find",
                "window_ref": binding.window_ref,
                "query": {"name_contains": "Save as"},
                "limit": 5,
            },
        )
        opened = (
            bool(found.get("matches")) or len(after.get("elements") or ()) >= before + 3
        )
        await h.step("observe", 6, app="Notepad", last_step=False)
        closed = await h.step("press_keys", 7, app="Notepad", keys="ESCAPE")
        return clicked.get("ok") is True and opened and h.pictures.shown > 0, {
            "attempts": attempts,
            "snapped_to_text": clicked.get("snapped_to_text"),
            "frame": list(look.frame),
            "window_rect": [round(v, 1) for v in look.rect.as_tuple()],
            "menu_frame_px": [round(mapped[0], 1), round(mapped[1], 1)],
            "click": _outcome(clicked),
            "menu_opened": opened,
            "pictures_shown": h.pictures.shown,
            "escape": _outcome(closed),
        }

    await _case(
        rows,
        "P1",
        "Picture click (look + click_point) opens Notepad's File menu",
        picture_click,
    )

    async def screen_text():
        # Windows' own OCR on the picture of Notepad: it must read the menu.
        h.utter("Read the text on the Notepad window.")
        looked = await h.step("look", 1, app="Notepad")
        lines = looked.get("text_lines") or []
        found = any("file" in line.casefold() for line in lines)
        return looked.get("ok") is True and found, {
            "look": _outcome(looked),
            "lines": len(lines),
            "first_lines": [line[:40] for line in lines[:5]],
        }

    await _case(
        rows,
        "T1",
        "Screen text recognition reads the Notepad window (exact text clicks)",
        screen_text,
    )

    async def program_identity():
        # Desktop apps listed by a bare AppUserModelID (Chrome, Brave, VS Code)
        # are verified by their Start-menu shortcut's target program.
        from jarvis.computer import window_identity

        entries = await asyncio.to_thread(_catalog_entries)
        bare = [
            entry
            for entry in entries
            if "!" not in entry.app_id and "\\" not in entry.app_id
        ]
        resolved = []
        for entry in bare[:60]:
            target = await asyncio.to_thread(
                window_identity.shortcut_target, entry.app_id
            )
            if target:
                resolved.append(entry.display_name)
        return (not bare or bool(resolved)), {
            "bare_id_apps": len(bare),
            "checked": min(len(bare), 60),
            "program_known": len(resolved),
            "examples": resolved[:6],
        }

    await _case(
        rows,
        "I1",
        "Installer-based apps (Chrome-style) can be verified by their program",
        program_identity,
    )

    return {"cases": rows, "steps": h.timings, "fixture": fixture.name}


def _catalog_entries():
    from jarvis.hands.app_catalog import WindowsAppsFolderCatalog

    try:
        import pythoncom

        pythoncom.CoInitialize()
    except ImportError:  # pragma: no cover - Windows only
        pass
    return WindowsAppsFolderCatalog().entries()


def resources() -> dict[str, Any]:
    try:
        import psutil
    except ImportError:
        return {"available": False}
    names = {"computer-use.exe", "computer-use-windows-provider.exe"}
    procs = [
        p
        for p in psutil.process_iter(["name"])
        if (p.info["name"] or "").lower() in names
    ]
    for proc in procs:
        with contextlib.suppress(psutil.Error):
            proc.cpu_percent(None)
    time.sleep(5.0)
    out = []
    for proc in procs:
        with contextlib.suppress(psutil.Error):
            out.append(
                {
                    "name": proc.info["name"],
                    "rss_mb": round(proc.memory_info().rss / 1_048_576, 1),
                    "idle_cpu_percent": proc.cpu_percent(None),
                }
            )
    return {"available": True, "processes": out}


def report(summary: dict[str, Any]) -> str:
    lines = ["# HCU Hands acceptance — Stage 1 (model-free, physical)", ""]
    passed = sum(row["pass"] for row in summary["cases"])
    lines.append(f"Result: **{passed}/{len(summary['cases'])} cases passed**")
    lines.append("")
    lines.append("| Case | Result | ms | Evidence |")
    lines.append("|---|---|---:|---|")
    for row in summary["cases"]:
        evidence = json.dumps(row["evidence"], ensure_ascii=False)[:240]
        lines.append(
            f"| {row['id']} {row['title']} | {'PASS' if row['pass'] else 'FAIL'} "
            f"| {row['ms']} | `{evidence}` |"
        )
    by_action: dict[str, list[float]] = {}
    for item in summary["steps"]:
        by_action.setdefault(item["action"], []).append(item["ms"])
    lines += [
        "",
        "## Step latency (end-to-end through Authority)",
        "",
        "| Action | n | median ms | max ms |",
        "|---|---:|---:|---:|",
    ]
    for action, values in sorted(by_action.items()):
        lines.append(
            f"| {action} | {len(values)} | {statistics.median(values):.1f} | {max(values):.1f} |"
        )
    lines += [
        "",
        "## Engine processes after the run",
        "",
        "```json",
        json.dumps(summary.get("resources"), indent=2),
        "```",
    ]
    return "\n".join(lines) + "\n"


def voice_report(lab: Path) -> str:
    rows: list[dict[str, Any]] = []
    for log in sorted(lab.rglob("acceptance-*.jsonl")):
        for line in log.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                record = json.loads(line)
            except ValueError:
                continue
            message = str(record.get("message") or record.get("msg") or "")
            if message.startswith(
                (
                    "Desktop step",
                    "Desktop verified",
                    "Hands planner",
                    "Event loop stall",
                )
            ):
                rows.append({"log": log.name, "message": message[:300]})
    statuses: dict[str, int] = {}
    for row in rows:
        if row["message"].startswith("Desktop step"):
            part = row["message"].split("status=")[-1].split(" ")[0]
            statuses[part] = statuses.get(part, 0) + 1
    out = [
        "# HCU Hands acceptance — Stage 2 (voice) log summary",
        "",
        f"Desktop steps by status: `{json.dumps(statuses)}`",
        "",
        "```",
    ]
    out += [f"{row['log']}: {row['message']}" for row in rows[-200:]]
    out.append("```")
    return "\n".join(out) + "\n"


def main(argv: list[str] | None = None, *, config=None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out-dir", type=Path, required=True)
    parser.add_argument("--voice-report", action="store_true")
    args = parser.parse_args(argv)
    out = args.out_dir
    out.mkdir(parents=True, exist_ok=True)
    if args.voice_report:
        path = out / "hcu-hands-voice-report.md"
        path.write_text(voice_report(out), encoding="utf-8")
        print(f"Voice report: {path}")
        return 0
    if platform.system() != "Windows":
        raise SystemExit("Stage 1 runs on the owner's Windows machine only")
    from jarvis.capabilities.runtime import build_default_capability_runtime

    runtime = build_default_capability_runtime(ai_provider=None)
    try:
        runtime.refresh_catalog()
        prewarm = getattr(runtime, "prewarm_authority", None)
        if callable(prewarm):
            prewarm()
        summary = asyncio.run(run_stage1(runtime, out))
    finally:
        runtime.close()
    summary["resources"] = resources()
    summary["python"] = sys.version.split()[0]
    summary["platform"] = platform.platform()
    (out / "hcu-hands-stage1.json").write_text(
        json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    (out / "hcu-hands-stage1.md").write_text(report(summary), encoding="utf-8")
    passed = all(row["pass"] for row in summary["cases"])
    print(f"Stage 1 {'PASSED' if passed else 'FAILED'}: {out / 'hcu-hands-stage1.md'}")
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
