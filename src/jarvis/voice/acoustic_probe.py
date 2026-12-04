"""User-operated, offline acoustic evidence collection; never a voice policy.

Observe the existing native APM and actual render callbacks without filtering
or reclassifying audio. No cloud client, memory database or wake runtime opens.
Raw/processed microphone and render PCM are bounded and DPAPI sealed locally.
"""

from __future__ import annotations

import argparse
import asyncio
import io
import json
import os
import threading
import time
import wave
from collections import deque
from pathlib import Path

import numpy as np
from livekit import rtc

from jarvis.voice.audio import LocalAudioRuntime
from jarvis.voice.media_devices_audio import MediaDevicesAudioOutput

PURPOSE = "jarvis-acoustic-probe-v1"
RATE = 48000


class ApmTrace:
    """Observe successes AND exceptions normally swallowed by MediaDevices.

    Callback work is bounded to copying one 10 ms frame; no logging, disk I/O
    or DSP runs on the PortAudio threads. Read results after both devices close.
    """

    def __init__(self, *, max_frames=2000, rolling=False, gated=False):
        if not 1 <= max_frames <= 3000:
            raise ValueError("max_frames must be between 1 and 3000")
        self.max_frames = max_frames
        self.rolling = rolling
        self.frames = {
            name: deque(maxlen=max_frames) if rolling else []
            for name in ("raw", "processed", "render")
        }
        self.calls = dict.fromkeys(("capture", "render", "delay"), 0)
        self.errors = dict.fromkeys(self.calls, 0)
        self.delays = deque(maxlen=max_frames) if rolling else []
        self.truncated = False
        self.phases = {}
        self._apm = None
        self._originals = {}
        self._lock = threading.RLock()
        self._active = not gated
        self._scope = 0

    def _record(self, kind, frame, observed_at, *, pcm=None):
        with self._lock:
            if not self._active:
                return
            entries = self.frames[kind]
            if len(entries) >= self.max_frames:
                self.truncated = True
                if not self.rolling:
                    return
            if frame.sample_rate != RATE or frame.num_channels != 1:
                raise ValueError("Probe requires mono 48 kHz PCM")
            entries.append((observed_at, bytes(frame.data) if pcm is None else pcm))

    def _clear_scope(self):
        for entries in self.frames.values():
            entries.clear()
        self.delays.clear()
        self.calls = dict.fromkeys(self.calls, 0)
        self.errors = dict.fromkeys(self.errors, 0)
        self.truncated = False
        self.phases.clear()

    def start_scope(self):
        """Start an explicit wake's evidence; never retain preceding standby."""
        with self._lock:
            self._scope += 1
            self._clear_scope()
            self._active = True
            return self._scope

    def finish_scope(self, token):
        """Atomically detach one wake, disable recording and clear live buffers."""
        with self._lock:
            if not self._active or token != self._scope:
                return None
            snapshot = self.snapshot()
            self._active = False
            self._clear_scope()
            return snapshot

    def _current_scope(self):
        with self._lock:
            return self._scope if self._active else None

    def _same_scope(self, token):
        return token is not None and self._active and token == self._scope

    def install(self, apm):
        if self._apm is not None:
            raise RuntimeError("APM trace already installed")
        self._originals = {
            name: getattr(apm, name)
            for name in (
                "process_stream",
                "process_reverse_stream",
                "set_stream_delay_ms",
            )
        }
        self._apm = apm

        def capture(frame):
            observed_at = time.monotonic()
            token = self._current_scope()
            raw = bytes(frame.data) if token is not None else None
            failed = False
            try:
                return self._originals["process_stream"](frame)
            except Exception:
                failed = True
                raise
            finally:
                # Do not hold the diagnostic lock while native DSP runs.
                # Commit both sides of a capture together, in the same scope.
                with self._lock:
                    if self._same_scope(token):
                        self.calls["capture"] += 1
                        self.errors["capture"] += int(failed)
                        self._record("raw", frame, observed_at, pcm=raw)
                        if not failed:
                            self._record("processed", frame, observed_at)

        def render(frame):
            observed_at = time.monotonic()
            token = self._current_scope()
            pcm = bytes(frame.data) if token is not None else None
            failed = False
            try:
                return self._originals["process_reverse_stream"](frame)
            except Exception:
                failed = True
                raise
            finally:
                with self._lock:
                    if self._same_scope(token):
                        self.calls["render"] += 1
                        self.errors["render"] += int(failed)
                        self._record("render", frame, observed_at, pcm=pcm)

        def delay(value):
            token = self._current_scope()
            failed = False
            try:
                return self._originals["set_stream_delay_ms"](value)
            except Exception:
                failed = True
                raise
            finally:
                with self._lock:
                    if self._same_scope(token):
                        self.calls["delay"] += 1
                        self.errors["delay"] += int(failed)
                        if self.rolling or len(self.delays) < self.max_frames:
                            self.delays.append(value)

        try:
            apm.process_stream = capture
            apm.process_reverse_stream = render
            apm.set_stream_delay_ms = delay
        except Exception:
            self.restore()
            raise

    def restore(self):
        if self._apm is not None:
            for name, original in self._originals.items():
                setattr(self._apm, name, original)
            self._apm = None

    def snapshot(self):
        """Detach bounded evidence before sealing off the callback threads."""
        with self._lock:
            snapshot = ApmTrace(max_frames=self.max_frames)
            snapshot.frames = {
                kind: list(entries) for kind, entries in self.frames.items()
            }
            snapshot.delays = list(self.delays)
            snapshot.calls = dict(self.calls)
            snapshot.errors = dict(self.errors)
            snapshot.truncated = self.truncated
            snapshot.phases = dict(self.phases)
            return snapshot

    def summary(self):
        levels = {}
        for name, entries in self.frames.items():
            pcm = np.frombuffer(b"".join(data for _, data in entries), np.int16)
            energy = float(np.mean(pcm.astype(np.float64) ** 2)) if pcm.size else 0
            levels[name] = {
                "frames": len(entries),
                "seconds": pcm.size / RATE,
                "rms_dbfs": 10 * np.log10(energy / 32768**2) if energy else None,
            }
        result = {
            "calls": dict(self.calls),
            "errors": dict(self.errors),
            "delay_ms": {
                "min": min(self.delays, default=None),
                "max": max(self.delays, default=None),
            },
            "truncated": self.truncated,
            "levels": levels,
            "render_match": render_match(self.frames),
            "verdict": "measurements_only_not_acceptance",
        }
        if self.phases:
            result["phases"] = {}
            for name, (start, end) in self.phases.items():
                phase = ApmTrace(max_frames=self.max_frames)
                phase.frames = {
                    kind: [(t, pcm) for t, pcm in entries if start <= t < end]
                    for kind, entries in self.frames.items()
                }
                summary = phase.summary()
                result["phases"][name] = {
                    "levels": summary["levels"],
                    "render_match": summary["render_match"],
                }
        return result


def render_match(frames):
    """Report acoustic similarity, never use it as an identity or mute policy."""
    result = {}
    far = frames["render"]
    if not far:
        return result
    reference = np.frombuffer(b"".join(data for _, data in far), np.int16)[::6]
    reference = reference.astype(np.float64)
    reference -= reference.mean()
    for kind in ("raw", "processed"):
        entries = frames[kind]
        if not entries:
            continue
        capture = np.frombuffer(b"".join(data for _, data in entries), np.int16)[::6]
        capture = capture.astype(np.float64)
        capture -= capture.mean()
        energy = np.linalg.norm(capture) * np.linalg.norm(reference)
        if energy == 0:
            continue
        size = 1 << (capture.size + reference.size - 1).bit_length()
        correlation = np.fft.irfft(
            np.fft.rfft(capture, size) * np.conj(np.fft.rfft(reference, size)),
            size,
        )
        offsets = np.arange(-8000, 8001)
        elapsed_offset = entries[0][0] - far[0][0]
        allowed = np.abs(offsets / 8000 + elapsed_offset) <= 1
        offsets = offsets[allowed]
        if not offsets.size:
            continue
        values = np.abs(correlation[offsets % size])
        index = int(np.argmax(values))
        result[kind] = {
            "normalized_peak": float(values[index] / energy),
            "lag_ms": float((offsets[index] / 8000 + elapsed_offset) * 1000),
        }
    return result


def probe_signal(*, conversation=False):
    """A quiet, reproducible, speech-band signal with two-second silent edges."""
    t = np.arange(10 * RATE, dtype=np.float64) / RATE
    if conversation:
        # Persistent broadband excitation, unlike the quiet swept-tone probe.
        # Peak remains below the retained real reply's 26,307 PCM peak.
        rng = np.random.default_rng(426)
        frequencies = np.fft.rfftfreq(t.size, 1 / RATE)
        spectrum = np.fft.rfft(rng.normal(size=t.size))
        spectrum[(frequencies < 150) | (frequencies > 3500)] = 0
        signal = np.fft.irfft(spectrum, n=t.size)
        signal *= 0.6 + 0.4 * np.sin(2 * np.pi * 2.7 * t) ** 2
        signal *= np.minimum(t / 0.3, 1) * np.minimum((10 - t) / 0.3, 1)
        signal *= 20000 / max(1, np.max(np.abs(signal)))
        return np.concatenate((np.zeros(2 * RATE), signal, np.zeros(8 * RATE))).astype(
            np.int16
        )
    phase = 2 * np.pi * (180 * t + 0.5 * 270 * t**2)
    signal = sum(np.sin(k * phase + k / 7) / k for k in range(1, 5))
    envelope = (0.5 + 0.5 * np.sin(2 * np.pi * 3.7 * t)) ** 2
    signal *= envelope
    signal *= np.minimum(t / 0.15, 1) * np.minimum((10 - t) / 0.15, 1)
    signal *= 2500 / max(1, np.max(np.abs(signal)))
    return np.concatenate((np.zeros(2 * RATE), signal, np.zeros(2 * RATE))).astype(
        np.int16
    )


def seal_trace(directory, trace, protector):
    for name, entries in trace.frames.items():
        buffer = io.BytesIO()
        with wave.open(buffer, "wb") as wav:
            wav.setnchannels(1)
            wav.setsampwidth(2)
            wav.setframerate(RATE)
            for _, pcm in entries:
                wav.writeframes(pcm)
        (directory / (name + ".wav.sealed")).write_bytes(
            protector.seal(buffer.getvalue(), purpose=PURPOSE)
        )
    timing = {
        "frames": {k: [t for t, _ in v] for k, v in trace.frames.items()},
        "delay_ms": trace.delays,
        "phases": trace.phases,
    }
    (directory / "timing.json.sealed").write_bytes(
        protector.seal(json.dumps(timing).encode(), purpose=PURPOSE)
    )


async def collect(
    input_device, output_device, directory, protector, *, conversation_check=False
):
    devices = rtc.MediaDevices(
        input_sample_rate=RATE,
        output_sample_rate=RATE,
        num_channels=1,
        blocksize=480,
    )
    inputs = LocalAudioRuntime._attach_host_api_names(devices.list_input_devices())
    outputs = LocalAudioRuntime._attach_host_api_names(devices.list_output_devices())
    near = LocalAudioRuntime._resolve_device(inputs, input_device, kind="input")
    far = LocalAudioRuntime._resolve_device(outputs, output_device, kind="output")
    from jarvis.voice.media_devices_audio import MediaDevicesConversationRuntime

    MediaDevicesConversationRuntime._require_48k_output(far)
    # Same flags, sample rate and callback size as the production audio loop.
    capture = devices.open_input(
        input_device=near,
        queue_capacity=500,
        enable_aec=True,
        noise_suppression=True,
        high_pass_filter=True,
        auto_gain_control=True,
    )
    trace = ApmTrace(max_frames=3000 if conversation_check else 2000)
    output = MediaDevicesAudioOutput(devices, output_device=far)
    try:
        if capture.apm is None:
            raise RuntimeError("AEC processor unavailable")
        trace.install(capture.apm)
        await output.start()
        samples = (
            probe_signal(conversation=True) if conversation_check else probe_signal()
        )
        deadline = asyncio.get_running_loop().time()
        if conversation_check:
            trace.phases = {
                "echo_only": (deadline + 4, deadline + 7),
                "double_talk": (deadline + 8, deadline + 12),
                "near_only": (deadline + 15, deadline + 22),
            }
        phrase = "Nepal ki capital kya hai aur wahan ghoomne ke liye kaun si jagah achhi hain?"
        for start in range(0, samples.size, 480):
            if conversation_check and start == 7 * RATE:
                print(
                    "NOW speak over the signal, in your normal voice: " + phrase,
                    flush=True,
                )
            if conversation_check and start == 14 * RATE:
                print("NOW repeat after the signal has stopped: " + phrase, flush=True)
            await output.capture_frame(
                rtc.AudioFrame(samples[start : start + 480].tobytes(), RATE, 1, 480)
            )
            # Real-time pacing avoids stuffing the hidden OutputPlayer buffer.
            deadline += 0.01
            await asyncio.sleep(max(0, deadline - asyncio.get_running_loop().time()))
        output.flush()
        await asyncio.sleep(2)
    finally:
        try:
            await output.aclose()
        finally:
            try:
                await capture.aclose()
                await capture.source.aclose()
            finally:
                trace.restore()
                seal_trace(directory, trace, protector)
                (directory / "summary.json").write_text(
                    json.dumps(trace.summary(), indent=2), encoding="utf-8"
                )
    print(json.dumps(trace.summary(), indent=2))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input-device", required=True)
    parser.add_argument("--output-device", required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument(
        "--conversation-check",
        action="store_true",
        help="Conversation-level broadband signal and prompted speech; locally sealed, no cloud.",
    )
    args = parser.parse_args()
    if os.name != "nt":
        parser.error("Windows DPAPI is required")
    from jarvis.security.dpapi import WindowsDpapiKeyProtector

    directory = args.output_dir.resolve()
    directory.mkdir(parents=True, exist_ok=False)
    if args.conversation_check:
        print("Offline conversation-level probe. No cloud calls. About 25 seconds.")
        print(
            "Stay silent until NOW appears. Read the prompted sentence twice when asked."
        )
        print("A broadband signal will play, below the retained reply's peak level.")
    else:
        print(
            "Offline acoustic probe. No cloud calls. Stay silent for about 20 seconds."
        )
        print("A quiet test signal will play through the selected conversation output.")
    print(f"Locally sealed evidence: {directory}")
    asyncio.run(
        collect(
            args.input_device,
            args.output_device,
            directory,
            WindowsDpapiKeyProtector(),
            conversation_check=args.conversation_check,
        )
    )


if __name__ == "__main__":
    main()
