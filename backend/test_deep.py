import os
import sys
import threading

sys.path.insert(0, os.path.dirname(__file__))

import pytest

import database


@pytest.fixture
def temp_db(tmp_path, monkeypatch):
    monkeypatch.setattr(database, "DB_PATH", str(tmp_path / "deep.db"))
    database.init_db()
    yield


def test_agents_import_and_core_globals_exist(temp_db):
    import agents

    assert hasattr(agents, "_ADMISSION_CANCEL_EVENTS")
    assert hasattr(agents, "_ADMISSION_LOCK")
    assert hasattr(agents, "_complete_admission_now")
    assert hasattr(agents, "_schedule_admission_complete")
    assert hasattr(agents, "_assign_rescue_unit")
    assert hasattr(agents, "_schedule_rescue_complete")
    assert hasattr(agents, "run_crew_and_dispatch")


def test_admission_lock_can_be_acquired(temp_db):
    import agents

    acquired = agents._ADMISSION_LOCK.acquire(timeout=1)
    try:
        assert acquired is True
    finally:
        if acquired:
            agents._ADMISSION_LOCK.release()


def test_representative_sql_paths_are_valid(temp_db):
    conn = database.get_connection()
    conn.execute("PRAGMA foreign_keys=OFF")
    conn.execute("SAVEPOINT sql_paths")
    queries = [
        "UPDATE victims SET status='Deferred' WHERE incident_id=-999 AND status IN ('In_Transit','Reported')",
        "UPDATE incidents SET status='PAUSED_BY_OVERRIDE', paused_by_incident_id=-1 WHERE id=-999",
        "UPDATE victims SET status='In_Transit' WHERE incident_id=-999 AND status='Deferred'",
        "UPDATE incidents SET status='Rescue_Complete', paused_by_incident_id=NULL WHERE id=-999",
        "UPDATE victims SET status='Admitted', assigned_resource_id=1, admission_time=CURRENT_TIMESTAMP, placed_at='Test Hospital' WHERE incident_id=-999 AND needs_medical=1 AND status='In_Transit'",
        "INSERT INTO rescue_unit_assignments (incident_id, unit_id, dispatched_at, eta_minutes, distance_km, status, rescue_unit_name) VALUES (-999, -1, CURRENT_TIMESTAMP, 5.0, 3.0, 'Dispatched', 'Test Unit')",
        "UPDATE rescue_unit_assignments SET victims_rescued=5 WHERE incident_id=-999 AND status IN ('Dispatched','Rescue_Complete')",
        "UPDATE victims SET rescue_unit='Test Unit Alpha' WHERE incident_id=-999",
    ]
    for sql in queries:
        conn.execute(sql)
    conn.execute("ROLLBACK TO sql_paths")
    conn.close()


def test_thread_lock_smoke():
    lock = threading.Lock()
    assert lock.acquire(timeout=1)
    lock.release()
