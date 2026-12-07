"""Voice lab support: usage measurement and isolation of the lab runtime."""

import json
from dataclasses import replace
from types import SimpleNamespace

import pytest

from jarvis.config import JarvisConfig
from jarvis.conversation import ConversationRole, ConversationSession


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "mode", ["baseline", "no_personal", "no_speaker", "no_diagnostics", "qualification"]
)
async def test_parallel_input_refuses_modes_without_enforced_isolation(tmp_path, mode):
    from jarvis.voice.project_voice_lab import run_voice_lab

    config = replace(
        JarvisConfig(ai_provider="gemini"), speaker_evidence_enforcement=True
    )
    args = {
        "baseline": False,
        "personal": True,
        "diagnostics": object(),
        "parallel_input": True,
    }
    if mode == "baseline":
        args["baseline"] = True
    if mode == "no_personal":
        args["personal"] = False
    if mode == "no_speaker":
        config = replace(config, speaker_evidence_enforcement=False)
    if mode == "no_diagnostics":
        args["diagnostics"] = None
    if mode == "qualification":
        args["qualification"] = True
    with pytest.raises(ValueError):
        await run_voice_lab(config, tmp_path, **args)


@pytest.mark.asyncio
async def test_parallel_input_is_explicitly_wired_and_closed_without_expanding_tools(
    tmp_path, monkeypatch
):
    import asyncio

    from livekit import rtc

    from jarvis.voice.project_voice_lab import lab_tool_allowlist, run_voice_lab

    created, observed, closed = [], [], []

    class Transcriber:
        async def __call__(self, wav, latin):
            raise AssertionError("No inference without speech")

        async def aclose(self):
            closed.append(True)

    def create(config, audit):
        created.append(True)
        return Transcriber()

    monkeypatch.setattr(
        "jarvis.voice.livekit_session.create_free_input_transcriber", create
    )

    class Diagnostics:
        def audio_tap(self, bridge):
            return lambda frame, at: observed.append(at)

        async def aclose(self):
            pass

    def builder(config, **kwargs):
        assert kwargs["tool_allowlist"] == lab_tool_allowlist(
            baseline=False, personal=True
        )
        assert kwargs["automatic_learning"] is False

        class Runtime:
            audio = SimpleNamespace()

            async def run(self):
                assert self.audio._integrated_lab_output is True
                closers = []
                bridge = SimpleNamespace(
                    livekit_session=rtc.EventEmitter(),
                    add_close_observer=closers.append,
                    conversation=SimpleNamespace(user_activity_epoch=0),
                )
                tap = kwargs["session_audio_tap"](bridge)
                tap(rtc.AudioFrame(b"\x00\x00" * 480, 48000, 1, 480), 1.0)
                for close in closers:
                    close()
                await asyncio.sleep(0)

        return Runtime()

    await run_voice_lab(
        replace(JarvisConfig(ai_provider="gemini"), speaker_evidence_enforcement=True),
        tmp_path,
        baseline=False,
        personal=True,
        diagnostics=Diagnostics(),
        parallel_input=True,
        runtime_builder=builder,
    )
    assert created == [True] and observed == [1.0] and closed == [True]


class _FakeSession:
    def __init__(self):
        self.handlers = {}

    def on(self, name, handler):
        self.handlers[name] = handler

    def emit(self, name, **fields):
        self.handlers[name](SimpleNamespace(**fields))


class _FakeBridge:
    def __init__(self, conversation):
        self.conversation = conversation
        self.closers = []

    def add_close_observer(self, closer):
        self.closers.append(closer)


def _usage(input_tokens, *, audio=0, text=0, cached=0, output=0):
    return SimpleNamespace(
        model_usage=[
            SimpleNamespace(
                type="llm_usage",
                provider="google",
                model="gemini-3.8-live",
                input_tokens=input_tokens,
                input_cached_tokens=cached,
                input_audio_tokens=audio,
                input_text_tokens=text,
                output_tokens=output,
                output_audio_tokens=output,
                output_text_tokens=0,
            ),
            SimpleNamespace(type="tts_usage"),  # other usage kinds are ignored
        ]
    )


def test_usage_meter_reports_per_response_deltas_without_content(tmp_path, monkeypatch):
    import jarvis.voice.voice_usage_meter as meter_module
    from jarvis.voice.voice_usage_meter import VoiceUsageMeter

    clock = iter([10.0, 10.8, 20.0, 21.5])
    monkeypatch.setattr(meter_module, "monotonic", lambda: next(clock))
    conversation = ConversationSession()
    conversation.start()
    conversation.accept_turn(ConversationRole.USER, "My secret plan is Goa")
    session, bridge = _FakeSession(), _FakeBridge(conversation)
    meter = VoiceUsageMeter(tmp_path / "usage.jsonl", mode="project_memory")
    meter.attach(session, bridge)
    for _ in range(2):
        session.emit("user_state_changed", old_state="speaking", new_state="listening")
        session.emit("agent_state_changed", old_state="thinking", new_state="speaking")
    # session_usage_updated is cumulative; Gemini's prompt is the whole context.
    session.emit(
        "session_usage_updated", usage=_usage(1000, audio=400, text=600, output=50)
    )
    session.emit(
        "session_usage_updated", usage=_usage(1000, audio=400, text=600, output=50)
    )
    session.emit(
        "session_usage_updated", usage=_usage(3500, audio=900, text=2600, output=120)
    )
    session.emit(
        "function_tools_executed",
        function_calls=[SimpleNamespace(name="prepare_project_turn")],
    )
    bridge.closers[0]()
    text = (tmp_path / "usage.jsonl").read_text()
    row = json.loads(text)
    assert row["latency_ms"]["values"] == [800.0, 1500.0]
    assert row["responses"] == 2 and row["user_turns"] == 1
    assert row["input_per_response"] == {
        "values": [1000, 2500],
        "first": 1000,
        "peak": 2500,
    }
    assert row["tokens"]["input"] == 3500 and row["tokens"]["input_text"] == 2600
    assert row["tokens"]["output"] == 120 and row["usage_updates"] == 2
    assert row["tool_calls"] == {"prepare_project_turn": 1}
    assert "metrics_collected" not in session.handlers  # deprecated in LiveKit 1.8
    assert "Goa" not in text and "secret" not in text
    with pytest.raises(ValueError):
        VoiceUsageMeter(tmp_path / "x", mode="production")


def test_voice_lab_refuses_memory_outside_the_lab_and_disables_paid(
    tmp_path, monkeypatch
):
    from dataclasses import replace

    import jarvis.memory.runtime as memory_runtime
    from jarvis.config import JarvisConfig
    from jarvis.voice.project_voice_lab import require_isolated_memory, voice_lab_config

    lab = tmp_path / "lab"
    lab.mkdir()
    monkeypatch.setattr(
        memory_runtime, "default_memory_database_path", lambda: tmp_path / "memory.db"
    )
    with pytest.raises(RuntimeError, match="not inside the isolated lab"):
        require_isolated_memory(lab)
    monkeypatch.setattr(
        memory_runtime, "default_memory_database_path", lambda: lab / "memory.db"
    )
    assert require_isolated_memory(lab) == (lab / "memory.db").resolve()
    config = voice_lab_config(replace(JarvisConfig(), ai_provider="gemini"))
    assert config.memory_enabled and not config.gemini_fallback.enabled
    assert config.personal_context_mode == "off"
    assert not config.memory_semantic_recall_enabled
    assert not config.work_orchestration_enabled


@pytest.mark.asyncio
async def test_voice_lab_baseline_passes_no_project_memory(tmp_path):
    from jarvis.voice.project_voice_lab import project_memory_factory, run_voice_lab

    calls = []

    class Runtime:
        async def run(self):
            calls.append("run")

    def builder(config, **kwargs):
        calls.append(sorted(kwargs))
        return Runtime()

    await run_voice_lab(object(), tmp_path, baseline=True, runtime_builder=builder)
    await run_voice_lab(object(), tmp_path, baseline=False, runtime_builder=builder)
    assert calls == [
        ["tool_allowlist", "voice_session_observer"],
        "run",
        ["project_memory_factory", "tool_allowlist", "voice_session_observer"],
        "run",
    ]
    assert callable(project_memory_factory)


# -- FIX4: Hands in the qualification lab ----------------------------------------
#
# Live qualification at 8155df0d: every open_app returned status=unavailable
# (ok=False, verified=False) because the lab process never had the installed
# profile's managed winapp CLI on PATH; production gets it from
# Set-JarvisStorage.ps1. Hands' policy and execution path are unchanged.


def test_lab_uses_the_installed_profiles_managed_winapp(tmp_path):
    from jarvis.voice.project_voice_lab import managed_tool_path

    state = tmp_path / "LocalState"
    winapp = state / "tools" / "winapp"
    winapp.mkdir(parents=True)
    (winapp / "winapp.exe").write_bytes(b"")
    profile = state / "machine.json"
    env = {"PATH": str(tmp_path / "bin")}
    assert managed_tool_path(profile, env) == winapp.resolve()
    assert env["PATH"].split(__import__("os").pathsep)[0] == str(winapp.resolve())


def test_lab_keeps_an_existing_winapp_and_never_invents_one(tmp_path):
    import os
    import stat

    from jarvis.voice.project_voice_lab import managed_tool_path

    profile = tmp_path / "LocalState" / "machine.json"
    env = {"PATH": str(tmp_path / "bin")}
    assert managed_tool_path(profile, env) is None  # nothing installed
    assert env["PATH"] == str(tmp_path / "bin")
    on_path = tmp_path / "bin"
    on_path.mkdir()
    tool = on_path / ("winapp.exe" if os.name == "nt" else "winapp")
    tool.write_bytes(b"")
    tool.chmod(tool.stat().st_mode | stat.S_IEXEC)
    assert managed_tool_path(profile, env) is None  # already resolvable
    assert env["PATH"] == str(on_path)


@pytest.mark.asyncio
@pytest.mark.parametrize("learning", [False, True])
async def test_on_demand_personal_keeps_native_audio_and_existing_authority(
    tmp_path, learning
):
    from jarvis.voice.project_voice_lab import (
        BASELINE_TOOLS,
        PERSONAL_LEARNING_TOOLS,
        PERSONAL_READ_TOOLS,
        run_voice_lab,
        voice_lab_config,
    )

    # Even a machine profile that activates project voice must not attach it.
    config = voice_lab_config(
        replace(JarvisConfig(ai_provider="gemini"), project_memory_mode="voice"),
        personal=True,
        speaker_evidence=True,
    )
    calls = []

    class Diagnostics:
        def audio_tap(self, bridge):
            raise AssertionError("No microphone in the construction test")

        async def aclose(self):
            calls.append("closed")

    class Runtime:
        audio = SimpleNamespace()

        async def run(self):
            assert not hasattr(self.audio, "_integrated_lab_output")
            assert not hasattr(self.audio, "_lab_acoustic_trace")
            calls.append("run")

    def builder(config, **kwargs):
        assert config.project_memory_mode == "off"
        assert config.personal_context_mode == config.personal_learning_mode == "apply"
        assert config.memory_enabled
        assert config.speaker_shadow_enabled and config.speaker_evidence_enforcement
        assert config.follow_up_window_bounded
        assert config.speaker_owner_min_cosine == 0.45
        assert not config.gemini_fallback.enabled
        assert "project_memory_factory" not in kwargs
        assert kwargs.get("automatic_learning", True) is learning
        allowed = BASELINE_TOOLS | PERSONAL_READ_TOOLS
        if learning:
            allowed |= PERSONAL_LEARNING_TOOLS
        assert kwargs["tool_allowlist"] == allowed
        assert "prepare_project_turn" not in allowed
        return Runtime()

    await run_voice_lab(
        config,
        tmp_path,
        baseline=False,
        personal=True,
        learning=learning,
        diagnostics=Diagnostics(),
        on_demand_personal=True,
        runtime_builder=builder,
    )
    assert calls == ["run", "closed"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "invalid",
    [
        "baseline",
        "qualification",
        "no_personal",
        "no_diagnostics",
        "no_enforcement",
        "no_shadow",
        "unbounded",
        "no_memory",
        "parallel",
        "tool_only",
    ],
)
async def test_on_demand_personal_rejects_incompatible_modes(tmp_path, invalid):
    from jarvis.voice.project_voice_lab import run_voice_lab, voice_lab_config

    config = voice_lab_config(
        JarvisConfig(ai_provider="gemini"),
        personal=True,
        speaker_evidence=True,
    )
    args = {
        "baseline": False,
        "personal": True,
        "diagnostics": object(),
        "on_demand_personal": True,
    }
    changes = {
        "baseline": {"baseline": True},
        "qualification": {"qualification": True},
        "no_personal": {"personal": False},
        "no_diagnostics": {"diagnostics": None},
        "parallel": {"parallel_input": True},
        "tool_only": {"fast_path": False},
    }
    if invalid in changes:
        args.update(changes[invalid])
    else:
        config = replace(
            config,
            **{
                "no_enforcement": {"speaker_evidence_enforcement": False},
                "no_shadow": {"speaker_shadow_enabled": False},
                "unbounded": {"follow_up_window_bounded": False},
                "no_memory": {
                    "personal_context_mode": "off",
                    "personal_learning_mode": "off",
                    "memory_enabled": False,
                },
            }[invalid],
        )

    def forbidden_builder(*args, **kwargs):
        raise AssertionError("Invalid mode must fail before runtime construction")

    with pytest.raises(ValueError, match="On-demand personal"):
        await run_voice_lab(config, tmp_path, runtime_builder=forbidden_builder, **args)


@pytest.mark.asyncio
async def test_native_acoustic_evidence_and_quiet_wake_are_independent_of_parallel_input(
    tmp_path, monkeypatch
):
    from livekit import rtc

    from jarvis.voice.project_voice_lab import run_voice_lab, voice_lab_config

    config = voice_lab_config(
        JarvisConfig(ai_provider="gemini"),
        personal=True,
        speaker_evidence=True,
    )
    recorded = []

    def forbidden(*args, **kwargs):
        raise AssertionError("Native evidence must not create a transcription client")

    monkeypatch.setattr(
        "jarvis.voice.livekit_session.create_free_input_transcriber", forbidden
    )

    class Diagnostics:
        def attach(self, session, bridge):
            pass

        def audio_tap(self, bridge):
            return None

        def record_request_audio(self, *args):
            pass

        def record_acoustic_trace(self, snapshot):
            recorded.append(snapshot)

        async def aclose(self):
            pass

    def builder(config, **kwargs):
        class Runtime:
            audio = SimpleNamespace()

            async def run(self):
                assert not hasattr(self.audio, "_integrated_lab_output")
                trace = self.audio._lab_acoustic_trace
                session = rtc.EventEmitter()
                bridge = _FakeBridge(ConversationSession())
                bridge.livekit_session = session
                kwargs["voice_session_observer"](session, bridge)
                assert session._jarvis_lab_quiet_wake is True
                assert not hasattr(session, "_jarvis_integrated_lab")
                assert callable(session._jarvis_record_request_audio)
                tap = kwargs["session_audio_tap"](bridge)
                frame = rtc.AudioFrame(bytes(960), 48000, 1, 480)
                tap(frame, 1.0)
                trace._record("raw", frame, 1.0)
                callbacks = []
                session.emit(
                    "speech_created",
                    SimpleNamespace(
                        speech_handle=SimpleNamespace(
                            add_done_callback=callbacks.append
                        )
                    ),
                )
                callbacks[0](SimpleNamespace(interrupted=True))
                trace._record("raw", frame, 2.0)
                for close in bridge.closers:
                    close()
                # A late callback cannot record after this scope closes.
                callbacks[0](SimpleNamespace(interrupted=True))
                assert trace._current_scope() is None

        return Runtime()

    await run_voice_lab(
        config,
        tmp_path,
        baseline=False,
        personal=True,
        diagnostics=Diagnostics(),
        on_demand_personal=True,
        acoustic_evidence=True,
        quiet_wake=True,
        runtime_builder=builder,
    )
    assert len(recorded) == 2
    assert [at for at, _ in recorded[0].frames["raw"]] == [1.0]
    assert [at for at, _ in recorded[1].frames["raw"]] == [1.0, 2.0]


@pytest.mark.asyncio
async def test_quiet_wake_cannot_change_an_existing_lab_mode(tmp_path):
    from jarvis.voice.project_voice_lab import run_voice_lab

    with pytest.raises(ValueError, match="Quiet wake"):
        await run_voice_lab(
            JarvisConfig(ai_provider="gemini"),
            tmp_path,
            baseline=True,
            quiet_wake=True,
            runtime_builder=lambda *_args, **_kwargs: pytest.fail("built runtime"),
        )
