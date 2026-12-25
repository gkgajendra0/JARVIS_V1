"""Owner releases: exact slots, a three-day watch on real use, safe rollback."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from jarvis.promotion.owner_release import (
    MAX_OBSERVATION_SECONDS,
    MIN_RUNTIME_SECONDS,
    OBSERVATION_SECONDS,
    OwnerReleaseError,
    OwnerReleases,
    WatchStore,
)
from jarvis.promotion.release import (
    DeploymentMetadataStore,
    GitReleaseStager,
    RecoveryPhase,
)

T0 = 1_800_000_000.0
HOUR = 3600.0


def _git(*args, cwd):
    return subprocess.run(
        ["git", *args], cwd=cwd, check=True, capture_output=True, text=True
    ).stdout.strip()


@pytest.fixture
def world(tmp_path):
    origin = tmp_path / "origin.git"
    _git("init", "-q", "--bare", "-b", "main", str(origin), cwd=tmp_path)
    app = tmp_path / "App"
    _git("clone", "-q", str(origin), str(app), cwd=tmp_path)
    _git("config", "user.email", "t@example.com", cwd=app)
    _git("config", "user.name", "t", cwd=app)
    migrations = app / "src/jarvis/memory/migrations"
    migrations.mkdir(parents=True)
    (migrations / "0001_init.sql").write_text("-- init\n")
    (app / "pyproject.toml").write_text("[project]\nname='x'\ndependencies=[]\n")
    _git("add", ".", cwd=app)
    _git("commit", "-qm", "v1", cwd=app)
    _git("push", "-q", "origin", "main", cwd=app)

    class World:
        pass

    w = World()
    w.app, w.tmp = app, tmp_path
    w.now = [T0]
    w.notes = []
    w.broken_build = set()  # release shas whose environment fails to build
    w.unhealthy = set()  # environment names that are broken

    class Environments:
        def __init__(self):
            self.root = tmp_path / "envs"
            self.pruned = []

        def ensure(self, root):
            from jarvis.promotion.release_env import ReleaseEnv, ReleaseEnvError

            sha = Path(root).name
            if sha in w.broken_build:
                raise ReleaseEnvError("installing the release's dependencies failed")
            env = self.root / f"env-{sha[:8]}"
            (env / "bin").mkdir(parents=True, exist_ok=True)
            (env / "Scripts").mkdir(parents=True, exist_ok=True)
            (env / "bin" / "python").write_text("")
            (env / "Scripts" / "python.exe").write_text("")
            return ReleaseEnv(env, env.name)

        def healthy(self, env):
            return Path(env).name not in w.unhealthy

        def prune(self, keep):
            self.pruned.append(set(keep))
            return []

    w.environments = Environments()
    w.releases = OwnerReleases(
        app,
        metadata=DeploymentMetadataStore(tmp_path / "deploy"),
        stager=GitReleaseStager(app, tmp_path / "releases"),
        watches=WatchStore(tmp_path / "deploy" / "owner_releases.db"),
        notify=lambda kind, key, text: w.notes.append((kind, key, text)),
        clock=lambda: w.now[0],
        environments=w.environments,
        config=lambda: "c" * 64,
    )
    return w


def _merge(world, name, *, migration=False):
    """A commit merged into main on GitHub (pushed to origin)."""

    other = world.tmp / f"merge-{name}"
    _git("clone", "-q", str(world.tmp / "origin.git"), str(other), cwd=world.tmp)
    _git("config", "user.email", "t@example.com", cwd=other)
    _git("config", "user.name", "t", cwd=other)
    (other / f"{name}.txt").write_text(name)
    if migration:
        (other / "src/jarvis/memory/migrations/0002_more.sql").write_text("-- more\n")
    _git("add", ".", cwd=other)
    _git("commit", "-qm", name, cwd=other)
    _git("push", "-q", "origin", "main", cwd=other)
    return _git("rev-parse", "HEAD", cwd=other)


def _log(world, lines):
    path = world.tmp / "logs" / "jarvis.jsonl"
    path.parent.mkdir(exist_ok=True)
    with path.open("a") as handle:
        for at, event in lines:
            handle.write(json.dumps({"timestamp": at, "event": event}) + "\n")
    return path


def test_first_use_adopts_the_running_revision_then_stages_the_merge(world):
    first = _git("rev-parse", "HEAD", cwd=world.app)
    sha = _merge(world, "v2")
    watch = world.releases.deploy()
    meta = world.releases.metadata
    assert meta.lkg().release_sha == first and meta.active().release_sha == first
    recovery = meta.recovery()
    assert (
        recovery.phase is RecoveryPhase.STAGED and recovery.candidate.release_sha == sha
    )
    assert Path(recovery.candidate.release_root).name == sha  # an exact release slot
    assert watch.phase == "pending" and watch.rollback_allowed
    with pytest.raises(OwnerReleaseError, match="already pending"):
        world.releases.deploy()


def test_only_merged_commits_whose_own_environment_builds_are_deployed(world):
    _git("commit", "-q", "--allow-empty", "-m", "local only", cwd=world.app)
    local = _git("rev-parse", "HEAD", cwd=world.app)
    _git("reset", "-q", "--hard", "HEAD~1", cwd=world.app)
    with pytest.raises(OwnerReleaseError, match="merged into main"):
        world.releases.deploy(local)
    sha = _merge(world, "v2")
    world.broken_build.add(sha)
    with pytest.raises(
        OwnerReleaseError, match="could not build this release's environment"
    ):
        world.releases.deploy()
    assert world.releases.metadata.recovery() is None
    world.broken_build.clear()
    world.releases.deploy()
    # Each release runs on its own interpreter; the first adopted one too.
    first = world.releases.metadata.lkg().release_sha
    assert world.releases.python_for(sha) != world.releases.python_for(first) != ""
    # Environments no release refers to are pruned; these three are kept.
    assert {f"env-{sha[:8]}", f"env-{first[:8]}"} <= world.environments.pruned[-1]


def _switch(world):
    sha = _merge(world, "v2")
    world.releases.deploy()
    target = world.releases.startup()
    assert target.release_sha == sha
    world.releases.started()
    return sha


def test_a_started_release_is_watched_and_accepted_only_with_real_use(world):
    sha = _switch(world)
    meta = world.releases.metadata
    assert meta.active().release_sha == sha and meta.lkg().release_sha != sha
    log = _log(world, [])
    world.now[0] = T0 + OBSERVATION_SECONDS + 60
    # Three days with no use: insufficient evidence, never success.
    assert world.releases.evaluate(log).startswith("insufficient evidence so far")
    assert meta.lkg().release_sha != sha
    # Real use: runtime and spoken turns.
    world.releases.tick(MIN_RUNTIME_SECONDS + 60)
    _log(
        world,
        [
            (T0 + 100 + i, f"Perf stages | scope=voice_turn | total_ms={900 + i}")
            for i in range(25)
        ]
        + [(T0 + 500, "Operator finished | state=done | steps=4")],
    )
    result = world.releases.evaluate(log)
    assert result.startswith("accepted"), result
    assert meta.lkg().release_sha == sha and meta.recovery() is None


def test_unused_for_two_weeks_asks_the_owner(world):
    _switch(world)
    world.now[0] = T0 + MAX_OBSERVATION_SECONDS + 60
    assert world.releases.evaluate(_log(world, [])).startswith("insufficient evidence:")
    assert world.notes[-1][0] == "intervention"


def test_worse_after_three_days_is_reported_not_rolled_back(world):
    sha = _switch(world)
    world.releases.tick(MIN_RUNTIME_SECONDS + 60)
    before = [
        (T0 - HOUR * 5 + i, f"Perf stages | scope=voice_turn | total_ms={800}")
        for i in range(20)
    ]
    after = [
        (T0 + 100 + i, f"Perf stages | scope=voice_turn | total_ms={2500}")
        for i in range(25)
    ]
    log = _log(world, before + after)
    world.now[0] = T0 + OBSERVATION_SECONDS + 60
    result = world.releases.evaluate(log)
    assert result.startswith("worse") and "slower" in world.notes[-1][2]
    assert world.releases.metadata.active().release_sha == sha  # still running


def test_three_failed_starts_roll_back_to_the_last_known_good(world):
    first = _git("rev-parse", "HEAD", cwd=world.app)
    sha = _merge(world, "v2")
    world.releases.deploy()
    for _ in range(3):
        assert world.releases.startup().release_sha == sha
        world.releases.start_failed()
    target = world.releases.startup()
    assert target.release_sha == first
    assert world.notes[-1][0] == "critical" and "went back" in world.notes[-1][2]
    world.releases.started()
    meta = world.releases.metadata
    assert meta.active().release_sha == first and meta.recovery() is None


def test_crash_loop_inside_the_window_rolls_back_once(world):
    first = _git("rev-parse", "HEAD", cwd=world.app)
    _switch(world)
    assert world.releases.exited() is None
    world.now[0] += 31 * 60  # spaced out: not a crash loop
    assert world.releases.exited() is None
    world.now[0] += 60
    assert world.releases.exited() is None
    world.now[0] += 60
    target = world.releases.exited()
    assert target is not None and target.release_sha == first


def test_no_automatic_rollback_across_a_schema_change(world):
    _merge(world, "v2", migration=True)
    watch = world.releases.deploy()
    assert not watch.rollback_allowed and "schema" in watch.rollback_reason
    world.releases.startup()
    world.releases.started()
    assert world.releases.scoreboard_result(False) is None
    assert world.notes[-1][0] == "critical" and "cannot roll back" in world.notes[-1][2]


def test_a_failing_scoreboard_on_the_release_rolls_back(world):
    first = _git("rev-parse", "HEAD", cwd=world.app)
    _switch(world)
    assert world.releases.scoreboard_result(None) is None  # could not run: not proof
    assert world.releases.scoreboard_result(False).release_sha == first


def test_a_broken_last_known_good_environment_is_not_a_safe_rollback(world):
    first = _git("rev-parse", "HEAD", cwd=world.app)
    _merge(world, "v2")
    world.releases.bootstrap()
    world.unhealthy.add(f"env-{first[:8]}")
    watch = world.releases.deploy()
    assert not watch.rollback_allowed and "environment" in watch.rollback_reason


def test_the_production_supervisor_starts_the_pending_release_and_falls_back(
    monkeypatch,
):
    from jarvis import dev_supervisor as sup

    events = []

    class Releases:
        def startup(self):
            events.append("startup")

        def start_failed(self):
            events.append("start_failed")

        def started(self):
            events.append("started")

        def exited(self):
            events.append("exited")

        def tick(self, s):
            events.append("tick")

        def evaluate(self, *a):
            return "watching"

        def scoreboard_result(self, ok):
            return None

    hooks = sup._OwnerReleaseHooks(Releases())
    hooks._scoreboard["started"] = True  # no background scoreboard in this test
    assert hooks.startup() is None
    hooks.started(None)
    hooks.start_failed()
    assert hooks.exited() is None
    monkeypatch.setattr(
        sup, "SqliteIncidentStore", lambda *_: (_ for _ in ()).throw(OSError("x"))
    )
    assert hooks.healthy(5.0) is None
    assert events[:5] == ["startup", "started", "start_failed", "exited", "tick"]

    class Broken:
        def __getattr__(self, name):
            def fail(*a):
                raise RuntimeError("boom")

            return fail

    broken = sup._OwnerReleaseHooks(Broken())
    assert broken.startup() is None and broken.exited() is None  # never stops JARVIS


def test_every_start_of_a_release_uses_its_own_interpreter(monkeypatch, tmp_path):
    """Self-repair restarts and switches too: not only the first start."""
    from jarvis import dev_supervisor as sup
    from jarvis.dev_control import RuntimeReleaseIdentity

    started = []

    class Process:
        pid = 1

        def poll(self):
            return None

    monkeypatch.setattr(
        sup.subprocess, "Popen", lambda args, **kw: started.append(args) or Process()
    )
    monkeypatch.setattr(sup, "_attach_windows_runtime_job", lambda _p: None)
    control = type(
        "C",
        (),
        {"child_environment": lambda self: {}, "watch_startup": lambda self, p: None},
    )()
    release = tmp_path / "rel"
    (release / "src").mkdir(parents=True)
    identity = RuntimeReleaseIdentity(
        release_sha="a" * 40,
        release_root=str(release),
        promotion_attempt_id="promotion_owner_x",
        config_digest="c" * 64,
    )

    class Releases:
        def python_for(self, sha):
            return "/envs/x/bin/python" if sha == "a" * 40 else ""

    monkeypatch.setattr(sup, "_RELEASE_PYTHON", None)
    sup._OwnerReleaseHooks(Releases())
    sup._start_jarvis(
        release, control, release_identity=identity
    )  # e.g. a self-repair restart
    assert started[-1][0] == "/envs/x/bin/python"
    sup._start_jarvis(
        tmp_path, control
    )  # the checkout (no release): the supervisor's own
    assert started[-1][0] == sup.sys.executable


@pytest.mark.skipif(
    __import__("os").environ.get("JARVIS_TEST_OFFLINE") == "1",
    reason="needs the package index",
)
def test_a_real_release_environment_is_built_checked_and_reused(tmp_path):
    """A real venv from a release's own dependency list (no extras)."""
    import sys as _sys

    from jarvis.promotion.release_env import ReleaseEnvironments

    release = tmp_path / "release"
    (release / "src" / "jarvis").mkdir(parents=True)
    (release / "src" / "jarvis" / "__init__.py").write_text("")
    (release / "src" / "jarvis" / "dev_control.py").write_text("")
    (release / "pyproject.toml").write_text(
        "[build-system]\nrequires=['setuptools>=68']\nbuild-backend='setuptools.build_meta'\n"
        "[project]\nname='jarvis-probe'\nversion='0'\ndependencies=[]\n"
        "[tool.setuptools.packages.find]\nwhere=['src']\n"
    )
    envs = ReleaseEnvironments(
        tmp_path / "envs", base_python=_sys.executable, extras=lambda _r: []
    )
    env = envs.ensure(release)
    assert env.python.is_file() and envs.healthy(env.path)
    assert envs.ensure(release).path == env.path  # same dependencies: reused
    assert envs.prune({env.digest}) == [] and envs.prune(set()) == [env.digest]


# -- third review (25 Dec): no other interpreter for a managed release ------------------


def _identity(root, sha="a" * 40, attempt="promotion_owner_x"):
    from jarvis.dev_control import RuntimeReleaseIdentity

    return RuntimeReleaseIdentity(
        release_sha=sha,
        release_root=str(root),
        promotion_attempt_id=attempt,
        config_digest="c" * 64,
    )


def _fake_popen(monkeypatch, sup):
    started = []

    class Process:
        pid = 1

        def poll(self):
            return None

    monkeypatch.setattr(
        sup.subprocess, "Popen", lambda args, **kw: started.append(args) or Process()
    )
    monkeypatch.setattr(sup, "_attach_windows_runtime_job", lambda _p: None)
    control = type(
        "C",
        (),
        {
            "child_environment": lambda self: {},
            "watch_startup": lambda self, p: None,
            "wait_for_child_ready": lambda self, **kw: None,
        },
    )()
    return started, control


def test_a_managed_release_with_a_missing_environment_is_never_started_elsewhere(
    monkeypatch, tmp_path
):
    """Reproduced on 0665c917: an empty lookup started the supervisor's Python."""
    from jarvis import dev_supervisor as sup
    from jarvis.promotion.release_env import ReleaseEnvironmentMissing

    started, control = _fake_popen(monkeypatch, sup)
    release = tmp_path / "rel"
    (release / "src").mkdir(parents=True)

    class Missing:
        def python_for(self, sha):
            raise ReleaseEnvironmentMissing("gone")

    class Broken:
        def python_for(self, sha):
            raise RuntimeError("store unreadable")

    for releases in (Missing(), Broken()):
        monkeypatch.setattr(sup, "_RELEASE_PYTHON", None)
        sup._OwnerReleaseHooks(releases)
        with pytest.raises(ReleaseEnvironmentMissing):
            sup._start_jarvis(release, control, release_identity=_identity(release))
    # Owner releases unavailable altogether: a managed release still fails closed.
    monkeypatch.setattr(sup, "_RELEASE_PYTHON", None)
    with pytest.raises(ReleaseEnvironmentMissing):
        sup._start_jarvis(release, control, release_identity=_identity(release))
    assert started == []
    # A release the owner-release watch does not manage keeps the old behaviour.
    sup._start_jarvis(
        release,
        control,
        release_identity=_identity(release, attempt="promotion_legacy_x"),
    )
    assert started[-1][0] == sup.sys.executable


def test_python_for_checks_the_environment_every_time(world):
    from jarvis.promotion.release_env import ReleaseEnvironmentMissing

    sha = _switch(world)
    assert world.releases.python_for(sha)
    world.unhealthy.add(f"env-{sha[:8]}")
    with pytest.raises(ReleaseEnvironmentMissing):
        world.releases.python_for(sha)
    with pytest.raises(ReleaseEnvironmentMissing):
        world.releases.python_for("f" * 40)  # no environment recorded at all


def test_a_missing_environment_rolls_back_at_once_to_a_healthy_last_known_good(world):
    first = _git("rev-parse", "HEAD", cwd=world.app)
    sha = _merge(world, "v2")
    world.releases.deploy()
    assert world.releases.startup().release_sha == sha
    world.unhealthy.add(f"env-{sha[:8]}")
    target = world.releases.environment_missing()  # not after three tries
    assert target is not None and target.release_sha == first
    assert world.notes[-1][0] == "critical" and "environment" in world.notes[-1][2]
    assert world.releases.python_for(first)
    # The Last Known Good's environment breaks too: the owner is told, no loop.
    world.unhealthy.add(f"env-{first[:8]}")
    assert world.releases.startup().release_sha == first
    assert world.releases.environment_missing() is None
    assert "previous version's own environment" in world.notes[-1][2]


def test_the_last_known_good_environment_is_checked_again_at_rollback(world):
    """Healthy at deploy time is not enough: it is checked when it is needed."""
    first = _git("rev-parse", "HEAD", cwd=world.app)
    _switch(world)
    world.unhealthy.add(f"env-{first[:8]}")
    assert world.releases.scoreboard_result(False) is None  # no rollback into it
    recovery = world.releases.metadata.recovery()
    watch = world.releases.watches.get(recovery.candidate.release_sha)
    assert watch.phase == "rollback_blocked"
    assert world.notes[-1][0] == "critical"
    assert "previous version's own environment" in world.notes[-1][2]


def test_a_switch_to_a_release_without_its_environment_goes_to_the_last_known_good(
    monkeypatch, tmp_path
):
    from jarvis import dev_supervisor as sup
    from jarvis.promotion.release_env import ReleaseEnvironmentMissing

    started, control = _fake_popen(monkeypatch, sup)
    new, old = tmp_path / "new", tmp_path / "old"
    for root in (new, old):
        (root / "src").mkdir(parents=True)
    target, lkg = _identity(new, "a" * 40), _identity(old, "b" * 40)
    events = []

    class Releases:
        def python_for(self, sha):
            if sha == "a" * 40:
                raise ReleaseEnvironmentMissing("gone")
            return "/envs/lkg/bin/python"

        def environment_missing(self):
            events.append("environment_missing")
            return lkg

        def started(self):
            events.append("started")

    monkeypatch.setattr(sup, "_RELEASE_PYTHON", None)
    hooks = sup._OwnerReleaseHooks(Releases())
    hooks._scoreboard["started"] = True
    config = type(
        "Cfg", (), {"startup_timeout_seconds": 1, "shutdown_timeout_seconds": 1}
    )()
    _process, identity = sup._switch_release(hooks, target, None, control, config)
    assert identity == lkg and started == [
        ["/envs/lkg/bin/python", "-m", "jarvis.voice.production_runtime"]
    ]
    assert events == ["environment_missing", "started"]


def test_the_scoreboard_runs_on_the_releases_own_interpreter(monkeypatch, tmp_path):
    from jarvis import dev_supervisor as sup

    ran = []

    class Done:
        returncode, stdout, stderr = 0, "", ""

    monkeypatch.setattr(
        sup.subprocess, "run", lambda args, **kw: ran.append(args) or Done()
    )

    class Inline:
        def __init__(self, target, **_):
            self.target = target

        def start(self):
            self.target()

    monkeypatch.setattr(sup.threading, "Thread", Inline)

    class Releases:
        def started(self):
            pass

        def python_for(self, sha):
            return "/envs/release/bin/python"

    monkeypatch.setattr(sup, "_RELEASE_PYTHON", None)
    hooks = sup._OwnerReleaseHooks(Releases())
    hooks.started(_identity(tmp_path))
    assert ran and ran[0][0] == "/envs/release/bin/python"
    assert hooks._scoreboard.get("ok") is True
