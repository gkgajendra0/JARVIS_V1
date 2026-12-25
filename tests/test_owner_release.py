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
    w.missing = {}
    w.releases = OwnerReleases(
        app,
        metadata=DeploymentMetadataStore(tmp_path / "deploy"),
        stager=GitReleaseStager(app, tmp_path / "releases"),
        watches=WatchStore(tmp_path / "deploy" / "owner_releases.db"),
        notify=lambda kind, key, text: w.notes.append((kind, key, text)),
        clock=lambda: w.now[0],
        requirements=lambda root: w.missing.get(Path(root).name, []),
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


def test_only_merged_commits_with_satisfied_dependencies_are_deployed(world):
    _git("commit", "-q", "--allow-empty", "-m", "local only", cwd=world.app)
    local = _git("rev-parse", "HEAD", cwd=world.app)
    _git("reset", "-q", "--hard", "HEAD~1", cwd=world.app)
    with pytest.raises(OwnerReleaseError, match="merged into main"):
        world.releases.deploy(local)
    sha = _merge(world, "v2")
    world.missing[sha] = ["requests not installed"]
    with pytest.raises(OwnerReleaseError, match="does not satisfy"):
        world.releases.deploy()
    assert world.releases.metadata.recovery() is None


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


def test_last_known_good_with_unsatisfied_dependencies_is_not_a_safe_rollback(world):
    first = _git("rev-parse", "HEAD", cwd=world.app)
    _merge(world, "v2")
    world.releases.bootstrap()
    world.missing[first] = ["old-lib not installed"]
    watch = world.releases.deploy()
    assert not watch.rollback_allowed and "dependencies" in watch.rollback_reason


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
