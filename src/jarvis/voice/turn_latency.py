"""End-to-end voice turn latency (local speech end -> reply audio starts).

Hands execution is only part of what the user waits for. Per USER turn this
records, with ``perf_counter``:

* ``transcript`` - local VAD speech end -> final input transcription;
* ``tools_done`` - speech end -> the turn's tool calls finished (if any);
* ``reply_audio`` - speech end -> the agent starts speaking again;
* ``tools_to_audio`` - tools finished -> agent speaking (the second model turn).

The renderer's own diagnostics add the already-queued player backlog, so the
audible start is ``reply_audio`` + backlog. Content-free: no text is logged.
"""

from __future__ import annotations

import time
from typing import Any

from jarvis.performance import stages as perf_timing


class VoiceTurnLatencyObserver:
    def __init__(self, session: Any) -> None:
        self._speech_end: float | None = None
        self._timer: perf_timing.StageTimer | None = None
        self._tools_done: float | None = None
        self._tool_calls = 0
        session.on("user_state_changed", self.observe_user_state)
        session.on("user_input_transcribed", self.observe_transcript)
        session.on("function_tools_executed", self.observe_tools)
        session.on("agent_state_changed", self.observe_agent_state)

    def observe_user_state(self, event: Any) -> None:
        old = str(getattr(event, "old_state", ""))
        new = str(getattr(event, "new_state", ""))
        if old == "speaking" and new != "speaking":
            self._speech_end = time.perf_counter()
            self._timer = perf_timing.StageTimer("voice_turn")
            self._timer.started = self._speech_end
            self._tools_done = None
            self._tool_calls = 0
        elif new == "speaking" and self._timer is not None and self._tools_done is None:
            # The user kept talking before any reply: this was not a turn end.
            self._timer = None
            self._speech_end = None

    def observe_transcript(self, event: Any) -> None:
        if self._timer is None or self._speech_end is None:
            return
        if getattr(event, "is_final", False) and "transcript" not in self._timer.stages:
            self._timer.add("transcript", perf_timing.elapsed_ms(self._speech_end))

    def observe_tools(self, event: Any) -> None:
        if self._timer is None or self._speech_end is None:
            return
        self._tools_done = time.perf_counter()
        calls = getattr(event, "function_calls", None) or ()
        self._tool_calls += len(calls)
        self._timer.add("tools_done", perf_timing.elapsed_ms(self._speech_end))

    def observe_agent_state(self, event: Any) -> None:
        if str(getattr(event, "new_state", "")) != "speaking":
            return
        timer, speech_end = self._timer, self._speech_end
        if timer is None or speech_end is None:
            return
        timer.add("reply_audio", perf_timing.elapsed_ms(speech_end))
        if self._tools_done is not None:
            timer.add("tools_to_audio", perf_timing.elapsed_ms(self._tools_done))
        timer.label(tool_calls=self._tool_calls)
        timer.emit("reply_started")
        self._timer = None
        self._speech_end = None
