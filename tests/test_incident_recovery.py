"""Incidents follow recovery and recurrence (owner PC, 23 Dec 2026: 14 open).

A component back to healthy mitigates its open incidents; the same problem
coming back later reopens that incident instead of adding a new one.
"""

from jarvis.incidents import IncidentService, IncidentStatus, SqliteIncidentStore
from jarvis.self_model import HealthSnapshot, HealthState


def snap(state, at, reason="capability_failed"):
    return HealthSnapshot(
        component_id="capability_runtime",
        state=state,
        evaluated_at_epoch=at,
        reason_codes=(reason,),
        summaries=("fictional",),
        sources=("test",),
    )


def service(tmp_path):
    store = SqliteIncidentStore(tmp_path / "incidents.sqlite3")
    return store, IncidentService(store, grouping_window_seconds=60)


def test_recovery_mitigates_the_open_incident(tmp_path):
    store, incidents = service(tmp_path)
    opened = incidents.record_health_transition(
        snap(HealthState.HEALTHY, 100), snap(HealthState.DEGRADED, 101)
    )
    mitigated = incidents.record_recovery(
        snap(HealthState.DEGRADED, 101), snap(HealthState.HEALTHY, 130)
    )
    assert [m.incident_id for m in mitigated] == [opened.incident_id]
    loaded = store.get(opened.incident_id)
    assert loaded.status is IncidentStatus.MITIGATED
    assert loaded.root_cause is None  # recovery is not a fix
    store.close()


def test_same_problem_days_later_reopens_one_incident(tmp_path):
    store, incidents = service(tmp_path)
    first = incidents.record_health_transition(
        snap(HealthState.HEALTHY, 100), snap(HealthState.DEGRADED, 101)
    )
    incidents.record_recovery(
        snap(HealthState.DEGRADED, 101), snap(HealthState.HEALTHY, 130)
    )
    again = incidents.record_health_transition(
        snap(HealthState.HEALTHY, 200_000), snap(HealthState.DEGRADED, 200_001)
    )
    assert again.incident_id == first.incident_id
    assert again.status is IncidentStatus.OPEN
    assert len(store.list_recent(limit=10)) == 1
    store.close()


def test_a_different_problem_gets_its_own_incident(tmp_path):
    store, incidents = service(tmp_path)
    degraded = incidents.record_health_transition(
        snap(HealthState.HEALTHY, 100), snap(HealthState.DEGRADED, 101)
    )
    failed = incidents.record_health_transition(
        snap(HealthState.HEALTHY, 200_000), snap(HealthState.FAILED, 200_001)
    )
    assert failed.incident_id != degraded.incident_id
    store.close()


def test_investigated_and_unrelated_incidents_are_left_alone(tmp_path):
    store, incidents = service(tmp_path)
    opened = incidents.record_health_transition(
        snap(HealthState.HEALTHY, 100), snap(HealthState.DEGRADED, 101)
    )
    incidents.mark_investigating(opened.incident_id, now_epoch=102)
    assert (
        incidents.record_recovery(
            snap(HealthState.DEGRADED, 101), snap(HealthState.HEALTHY, 130)
        )
        == ()
    )
    assert (
        incidents.record_recovery(
            snap(HealthState.STARTING, 101), snap(HealthState.HEALTHY, 130)
        )
        == ()
    )
    store.close()
