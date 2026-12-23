"""Repair attempts interrupted by a supervisor stop are closed honestly.

Owner PC, 22 Dec 2026: two runtime restarts started and never recorded an
outcome (the supervisor stopped mid-repair). At the next start they are closed
as inconclusive, never as recovered; finished attempts are untouched.
"""

from jarvis.incidents import IncidentService, SqliteIncidentStore
from jarvis.self_repair import RepairVerdict
from jarvis.self_repair.supervisor import (
    SupervisorRepairController,
    build_runtime_child_exit_policy,
)


def _controller(path):
    store = SqliteIncidentStore(path)
    policy = build_runtime_child_exit_policy(max_attempts=3, cooldown_seconds=0)
    return store, SupervisorRepairController(IncidentService(store), policy=policy)


def test_unfinished_attempt_is_closed_inconclusive_after_restart(tmp_path):
    path = tmp_path / "incidents.sqlite3"
    store, controller = _controller(path)
    plan = controller.plan_unexpected_exit(
        exit_code=7, commit_sha="a" * 40, now_epoch=100
    )
    attempt = controller.start_attempt(plan, current_revision="a" * 40, now_epoch=101)
    store.close()  # the supervisor stops here, mid-repair

    store, controller = _controller(path)
    (closed,) = controller.close_interrupted_attempts(now_epoch=500)
    assert closed.attempt_id == attempt.attempt_id
    assert closed.verdict is RepairVerdict.INCONCLUSIVE
    assert closed.finished_at_epoch == 500
    assert controller.close_interrupted_attempts(now_epoch=600) == ()
    store.close()


def test_nothing_to_close_when_every_attempt_finished(tmp_path):
    store, controller = _controller(tmp_path / "incidents.sqlite3")
    assert controller.close_interrupted_attempts(now_epoch=10) == ()
    store.close()
