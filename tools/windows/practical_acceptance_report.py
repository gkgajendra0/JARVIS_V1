"""Summarise practical-acceptance JSONL logs into a W1-W8 stage-timing matrix.

Usage: python practical_acceptance_report.py LOG.jsonl [LOG2.jsonl ...] --out report.md

Reads only log event text and timestamps (no audio, no memory). For every USER turn
it reports the Hands path and stage timings, and for every barge-in the delay from
local speech onset to the server interruption, local fallback and player silencing.
Measurements are reported as observed; nothing is extrapolated.
"""

from __future__ import annotations

import argparse
import json
import re
from datetime import datetime
from pathlib import Path


def _records(path: Path):
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            record = json.loads(line)
        except json.JSONDecodeError:
            continue
        stamp = record.get("timestamp")
        event = str(record.get("event", ""))
        if not stamp:
            continue
        try:
            at = datetime.fromisoformat(stamp).timestamp()
        except ValueError:
            continue
        yield at, event


_FIELD = re.compile(r"(\w+)=([^\s|]+)")


def _fields(event: str) -> dict[str, str]:
    return dict(_FIELD.findall(event))


def summarise(path: Path) -> dict:
    turns: list[dict] = []
    barge_ins: list[dict] = []
    current: dict | None = None
    agent_state = "listening"
    pending_onset: float | None = None
    standby: dict = {}
    for at, event in _records(path):
        if event.startswith("user: "):
            text = event[len("user: ") :].split(" | turn_id=")[0].strip('"')
            current = {"at": at, "utterance": text}
            turns.append(current)
        elif current is not None and event.startswith("ASR shadow comparison"):
            current["asr_shadow"] = _fields(event)
        elif current is not None and event.startswith("Hands canonical command"):
            current["canonical"] = _fields(event).get("kind")
            current["operation"] = _fields(event).get("operation")
        elif current is not None and event.startswith("Hands semantic route"):
            current["route_ms"] = _fields(event).get("route_ms")
        elif current is not None and event.startswith("Hands planning latency"):
            current.setdefault("plan_ms", []).append(_fields(event).get("elapsed_ms"))
        elif current is not None and event.startswith("Hands fast path"):
            fields = _fields(event)
            current["normalization_ms"] = fields.get("normalization_ms")
            current["execution_ms"] = fields.get("execution_ms")
            current["status"] = fields.get("status")
        elif current is not None and event.startswith("Hands execution observation"):
            fields = _fields(event)
            current["execution_ms"] = fields.get("execution_ms")
            current["status"] = fields.get("status")
        elif current is not None and event.startswith("Hands voice goal latency"):
            fields = _fields(event)
            current["path"] = fields.get("path")
            current["total_ms"] = fields.get("total_ms")
        elif current is not None and event.startswith("Hands planning failed"):
            current["planning_failure"] = _fields(event).get("failure_kind", "failed")
        elif current is not None and "duplicate Hands tool call" in event:
            current["duplicates"] = current.get("duplicates", 0) + 1
        elif current is not None and event.startswith("App open stages"):
            current["app_open_stages"] = _fields(event)
        elif current is not None and event.startswith("App catalogue enumerated"):
            current.setdefault("catalogue_ms", []).append(
                _fields(event).get("elapsed_ms")
            )
        elif event.startswith("Voice agent state changed"):
            agent_state = event.rsplit("-> ", 1)[-1].strip()
        elif event.startswith("Voice user state changed") and event.endswith(
            "-> speaking"
        ):
            pending_onset = at if agent_state == "speaking" else None
            if pending_onset is not None:
                barge_ins.append({"onset": at})
        elif barge_ins and pending_onset is not None:
            item = barge_ins[-1]
            delta = round((at - item["onset"]) * 1000, 1)
            if "event=server_interrupted" in event and "server_ms" not in item:
                item["server_ms"] = delta
            elif "Local barge-in fallback |" in event and "local_ms" not in item:
                item["local_ms"] = delta
            elif "event=clear_buffer" in event and "clear_ms" not in item:
                item["clear_ms"] = delta
                buffered = _fields(event).get("player_buffer", "").rstrip("B")
                if buffered.isdigit():
                    # Already-rendered PCM still queued in the player at the clear.
                    item["player_before_s"] = f"{int(buffered) / 96000:.3f}"
            elif "player_backlog_bounded reason=clear_buffer" in event:
                item["player_after_s"] = _fields(event).get("after", "").rstrip("s")
            elif "Voice user state changed" in event and "-> listening" in event:
                item.setdefault("speech_ms", delta)
        if "Semantic voice-session standby accepted" in event:
            standby = {"accepted": at}
        elif standby and "standby acknowledgement finished playing" in event:
            standby["ack_finished_ms"] = round((at - standby["accepted"]) * 1000, 1)
        elif standby and "returned to local wake detection" in event:
            standby["wake_ready_ms"] = round((at - standby["accepted"]) * 1000, 1)
    hands_turns = [turn for turn in turns if "path" in turn or "canonical" in turn]
    return {"turns": hands_turns, "barge_ins": barge_ins, "standby": standby}


_PERF = re.compile(r"(\w+)=([^|]+?)\s*(?:\||$)")


def perf_stages(path: Path) -> dict[tuple[str, str], dict[str, list[float]]]:
    """Group ``Perf stages`` lines by (scope, outcome) -> stage -> values (ms)."""

    groups: dict[tuple[str, str], dict[str, list[float]]] = {}
    for _at, event in _records(path):
        if not event.startswith("Perf stages | "):
            continue
        fields = dict(_PERF.findall(event[len("Perf stages | ") :] + " |"))
        scope = fields.get("scope", "?")
        if scope == "capability":
            scope = f"capability:{fields.get('operation', '?')}"
        elif scope == "hands_goal":
            scope = f"hands_goal:{fields.get('path', '?')}"
        key = (scope, fields.get("outcome", "?"))
        bucket = groups.setdefault(key, {})
        for name, raw in fields.items():
            if not name.endswith("_ms"):
                continue
            try:
                value = float(raw.split("x")[0])
            except ValueError:
                continue
            bucket.setdefault(name[:-3], []).append(value)
    return groups


def _pct(values: list[float], q: float) -> float:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, max(0, round(q * (len(ordered) - 1))))]


def render_perf(path: Path) -> str:
    groups = perf_stages(path)
    if not groups:
        return ""
    lines = [
        "### Stage latency (p50 / p95 ms, n)",
        "",
        "| scope | outcome | stage | p50 | p95 | n |",
        "|---|---|---|---|---|---|",
    ]
    for (scope, outcome), stages in sorted(groups.items()):
        for stage, values in sorted(
            stages.items(), key=lambda item: (item[0] != "total", item[0])
        ):
            lines.append(
                f"| {scope} | {outcome} | {stage} | {_pct(values, 0.5):.1f} | "
                f"{_pct(values, 0.95):.1f} | {len(values)} |"
            )
    return "\n".join(lines) + "\n"


_REALTIME_COUNTS = (
    (
        "legacy capture QueueFull (frames lost)",
        "Exception in callback Queue.put_nowait(rtc.AudioFram",
    ),
    ("VAD slower than realtime", "VAD inference is slower than realtime"),
    (
        "model generations queued without barge-in",
        "Model-initiated Gemini generation queued",
    ),
    ("Hands continuations joined", "Hands continuation joined"),
    (
        "Hands superseded during orchestration",
        "Hands voice lease superseded during orchestration",
    ),
)


def realtime(path: Path) -> dict:
    counts = {label: 0 for label, _ in _REALTIME_COUNTS}
    stalls: list[tuple[float, str]] = []
    holds: list[dict[str, str]] = []
    mic: dict[str, str] = {}
    mic_max_lag = 0.0
    for _at, event in _records(path):
        for label, marker in _REALTIME_COUNTS:
            if event.startswith(marker) or marker in event[:120]:
                counts[label] += 1
        if event.startswith("Event loop stall |"):
            fields = _fields(event)
            stack = event.split("stack=", 1)[1] if "stack=" in event else "-"
            stalls.append((float(fields.get("duration_ms", 0)), stack))
        elif event.startswith("Microphone delivery delayed"):
            mic_max_lag = max(mic_max_lag, float(_fields(event).get("lag_ms", 0)))
        elif event.startswith("Microphone capture closed"):
            mic = _fields(event)
        elif event.startswith("Hands admission held"):
            holds.append(_fields(event))
    return {
        "counts": counts,
        "stalls": sorted(stalls, reverse=True),
        "holds": holds,
        "mic": mic,
        "mic_max_lag_ms": mic_max_lag,
    }


def render_realtime(path: Path) -> str:
    data = realtime(path)
    lines = ["### Realtime stability", ""]
    lines += [f"- {label}: {count}" for label, count in data["counts"].items()]
    mic = data["mic"]
    lines.append(
        "- microphone: delivered={d} dropped={x} portaudio_overflows={o} "
        "max_delivery_lag_ms={m} (warnings max lag {w:.0f} ms)".format(
            d=mic.get("delivered", "-"),
            x=mic.get("dropped", "-"),
            o=mic.get("portaudio_overflows", "-"),
            m=mic.get("max_delivery_lag_ms", "-"),
            w=data["mic_max_lag_ms"],
        )
    )
    for hold in data["holds"]:
        lines.append(
            f"- admission held: outcome={hold.get('outcome', '-')} "
            f"waited_ms={hold.get('waited_ms', '-')}"
        )
    lines += ["", f"Event-loop stalls >= 200 ms: {len(data['stalls'])}", ""]
    if data["stalls"]:
        lines += [
            "| ms | stack (innermost JARVIS frame ... innermost frames) |",
            "|---|---|",
        ]
        for duration, stack in data["stalls"][:15]:
            lines.append(f"| {duration:.0f} | {stack.replace('|', '/')} |")
    return "\n".join(lines) + "\n"


def render(name: str, summary: dict) -> str:
    lines = [f"## {name}", "", "### Hands turns", ""]
    lines.append(
        "| utterance | canonical | path | route ms | plan ms | norm ms | exec ms | "
        "total ms | status | failure | dup |"
    )
    lines.append("|---|---|---|---|---|---|---|---|---|---|---|")
    for turn in summary["turns"]:
        lines.append(
            "| {u} | {c} | {p} | {r} | {pl} | {n} | {e} | {t} | {s} | {f} | {d} |".format(
                u=turn["utterance"][:48].replace("|", "/"),
                c=turn.get("canonical", "-"),
                p=turn.get("path", "-"),
                r=turn.get("route_ms", "-"),
                pl=",".join(x or "?" for x in turn.get("plan_ms", [])) or "-",
                n=turn.get("normalization_ms", "-"),
                e=turn.get("execution_ms", "-"),
                t=turn.get("total_ms", "-"),
                s=turn.get("status", "-"),
                f=turn.get("planning_failure", "-"),
                d=turn.get("duplicates", 0),
            )
        )
    lines += ["", "### Barge-ins while the agent was speaking", ""]
    lines.append(
        "| onset (unix) | server interrupt ms | local fallback ms | clear ms | "
        "player backlog at clear (s) | after bound (s) | user speech ms |"
    )
    lines.append("|---|---|---|---|---|---|---|")
    for item in summary["barge_ins"]:
        lines.append(
            f"| {item['onset']:.3f} | {item.get('server_ms', 'none')} | "
            f"{item.get('local_ms', '-')} | {item.get('clear_ms', 'none')} | "
            f"{item.get('player_before_s', '-')} | {item.get('player_after_s', '-')} | "
            f"{item.get('speech_ms', '-')} |"
        )
    standby = summary["standby"]
    lines += [
        "",
        "### Standby",
        "",
        (
            f"acknowledgement finished: {standby.get('ack_finished_ms', '-')} ms "
            f"after acceptance; wake detection ready: "
            f"{standby.get('wake_ready_ms', '-')} ms"
        ),
        "",
    ]
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("logs", nargs="+", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    parts = ["# JARVIS practical acceptance stage report", ""]
    for log in args.logs:
        parts.append(render(log.name, summarise(log)))
        parts.append(render_realtime(log))
        parts.append(render_perf(log))
    args.out.write_text("\n".join(parts), encoding="utf-8")
    print(args.out)


if __name__ == "__main__":
    main()
