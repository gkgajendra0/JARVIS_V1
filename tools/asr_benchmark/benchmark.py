"""Isolated local ASR benchmark: latency, accuracy and resources per engine.

Usage:
  python benchmark.py --recordings DIR --engine vosk:C:/models/vosk-model-small-hi-0.22 \
      --engine whisper:small:cpu --engine sherpa:C:/models/<zipformer> --out report.md

Each engine runs in its own child process (fresh memory accounting, no cross-talk).
Audio is fed in 20 ms chunks. ``--realtime`` paces chunks at wall-clock speed so
endpointing latency is what a live microphone would see; without it, audio is fed
as fast as possible and *finalisation latency* (time spent after the last chunk
until the final hypothesis) plus real-time factor are reported.

Metrics per engine and language: romanized CER/WER, intent agreement with the
reference (same deterministic Hands command), p50/p95 finalisation latency, RTF,
model load time, CPU seconds and peak RSS.
"""

from __future__ import annotations

import argparse
import json
import multiprocessing as mp
import statistics
import time
import wave
from pathlib import Path

import numpy as np

CHUNK = 320  # 20 ms at 16 kHz


def _read_wav(path: Path) -> np.ndarray:
    with wave.open(str(path), "rb") as handle:
        if handle.getframerate() != 16_000 or handle.getnchannels() != 1:
            raise ValueError(f"{path.name}: expected 16 kHz mono")
        return np.frombuffer(handle.readframes(handle.getnframes()), dtype=np.int16)


def _percentile(values: list[float], q: float) -> float:
    if not values:
        return float("nan")
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, round(q * (len(ordered) - 1))))
    return ordered[index]


def _run_engine(spec: str, items: list[dict], root: str, realtime: bool, out) -> None:
    import psutil

    from jarvis.asr.engines import build_engine
    from jarvis.asr.metrics import cer, intent_agrees, wer

    process = psutil.Process()
    rss_before = process.memory_info().rss
    started = time.perf_counter()
    engine = build_engine(spec)
    load_ms = (time.perf_counter() - started) * 1000
    cpu_before = sum(process.cpu_times()[:2])
    peak_rss = process.memory_info().rss
    rows = []
    for item in items:
        audio = _read_wav(Path(root) / item["audio"])
        hyps: list[str] = []
        feed_started = time.perf_counter()
        for offset in range(0, len(audio), CHUNK):
            chunk = audio[offset : offset + CHUNK]
            hyps += [h.text for h in engine.accept(chunk)]
            if realtime:
                target = feed_started + (offset + len(chunk)) / 16_000
                delay = target - time.perf_counter()
                if delay > 0:
                    time.sleep(delay)
        audio_done = time.perf_counter()
        hyps += [h.text for h in engine.flush()]
        final_ms = (time.perf_counter() - audio_done) * 1000
        total_s = time.perf_counter() - feed_started
        hypothesis = " ".join(text for text in hyps if text).strip()
        peak_rss = max(peak_rss, process.memory_info().rss)
        rows.append(
            {
                "id": item["id"],
                "lang": item.get("lang", "?"),
                "reference": item["text"],
                "hypothesis": hypothesis,
                "cer": cer(item["text"], hypothesis),
                "wer": wer(item["text"], hypothesis),
                "intent_agrees": intent_agrees(item["text"], hypothesis),
                "finalisation_ms": final_ms,
                "rtf": total_s / max(len(audio) / 16_000, 1e-6),
            }
        )
    out.put(
        {
            "engine": spec,
            "load_ms": load_ms,
            "cpu_s": sum(process.cpu_times()[:2]) - cpu_before,
            "peak_rss_mb": peak_rss / 2**20,
            "rss_delta_mb": (peak_rss - rss_before) / 2**20,
            "rows": rows,
        }
    )


def _summary(result: dict) -> list[str]:
    lines = [
        f"### {result['engine']}",
        "",
        (
            f"load {result['load_ms']:.0f} ms · CPU {result['cpu_s']:.1f} s · "
            f"peak RSS {result['peak_rss_mb']:.0f} MB (+{result['rss_delta_mb']:.0f} MB)"
        ),
        "",
        "| lang | n | CER | WER | intent agreement | final p50 ms | final p95 ms | RTF p50 |",
        "|---|---|---|---|---|---|---|---|",
    ]
    rows = result["rows"]
    for lang in sorted({row["lang"] for row in rows}) + ["all"]:
        subset = [row for row in rows if lang == "all" or row["lang"] == lang]
        finals = [row["finalisation_ms"] for row in subset]
        lines.append(
            f"| {lang} | {len(subset)} | {statistics.mean(r['cer'] for r in subset):.3f} | "
            f"{statistics.mean(r['wer'] for r in subset):.3f} | "
            f"{sum(r['intent_agrees'] for r in subset)}/{len(subset)} | "
            f"{_percentile(finals, 0.5):.0f} | {_percentile(finals, 0.95):.0f} | "
            f"{_percentile([r['rtf'] for r in subset], 0.5):.2f} |"
        )
    lines += ["", "| id | reference | hypothesis | intent |", "|---|---|---|---|"]
    for row in rows:
        lines.append(
            f"| {row['id']} | {row['reference']} | {row['hypothesis'] or '—'} | "
            f"{'yes' if row['intent_agrees'] else 'NO'} |"
        )
    return lines + [""]


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--recordings", type=Path, required=True)
    parser.add_argument("--engine", action="append", required=True)
    parser.add_argument("--realtime", action="store_true")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    items = json.loads((args.recordings / "manifest.json").read_text(encoding="utf-8"))
    context = mp.get_context("spawn")
    results = []
    for spec in args.engine:
        queue = context.Queue()
        child = context.Process(
            target=_run_engine,
            args=(spec, items, str(args.recordings), args.realtime, queue),
        )
        child.start()
        result = None
        deadline = time.monotonic() + 3600
        while result is None and time.monotonic() < deadline:
            try:
                result = queue.get(timeout=5)
            except Exception:  # noqa: BLE001 - queue.Empty; check the child
                if not child.is_alive():
                    break
        results.append(
            result
            if result is not None
            else {"engine": spec, "error": f"child_exit_{child.exitcode}"}
        )
        child.join(timeout=30)
    lines = [
        "# Local ASR benchmark",
        "",
        f"recordings: {len(items)} · mode: {'realtime' if args.realtime else 'accelerated'}",
        "",
    ]
    for result in results:
        if "error" in result:
            lines += [f"### {result['engine']}", "", f"failed: {result['error']}", ""]
        else:
            lines += _summary(result)
    args.out.write_text("\n".join(lines), encoding="utf-8")
    args.out.with_suffix(".json").write_text(
        json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(args.out)


if __name__ == "__main__":
    main()
