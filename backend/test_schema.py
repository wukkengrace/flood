import os
import sys

sys.path.insert(0, os.path.dirname(__file__))

import pytest

import database


@pytest.fixture
def temp_db(tmp_path, monkeypatch):
    monkeypatch.setattr(database, "DB_PATH", str(tmp_path / "schema.db"))
    database.init_db()
    yield


def _columns(table):
    conn = database.get_connection()
    cols = [row[1] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()]
    conn.close()
    return cols


def test_expected_migration_columns_exist(temp_db):
    assert {"admission_time", "placed_at", "rescue_unit"}.issubset(_columns("victims"))
    assert {"paused_by_incident_id", "assigned_resource_id"}.issubset(_columns("incidents"))
    assert "rescue_unit_name" in _columns("rescue_unit_assignments")


def test_deferred_status_and_override_events_exist(temp_db):
    conn = database.get_connection()
    conn.execute("PRAGMA foreign_keys=OFF")
    conn.execute("INSERT INTO victims (incident_id, status) VALUES (-999, 'Deferred')")
    for evt in ("OVERRIDE_PAUSE", "OVERRIDE_RESUME"):
        conn.execute(
            "INSERT INTO dispatch_events (incident_id, event_type, message) VALUES (-999, ?, 'test')",
            (evt,),
        )
    conn.commit()
    victim_count = conn.execute("SELECT COUNT(*) FROM victims WHERE incident_id=-999").fetchone()[0]
    event_count = conn.execute("SELECT COUNT(*) FROM dispatch_events WHERE incident_id=-999").fetchone()[0]
    conn.close()
    assert victim_count == 1
    assert event_count == 2
