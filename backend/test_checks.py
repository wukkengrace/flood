import os
import sys

sys.path.insert(0, os.path.dirname(__file__))

import pytest

import database


@pytest.fixture
def temp_db(tmp_path, monkeypatch):
    monkeypatch.setattr(database, "DB_PATH", str(tmp_path / "checks.db"))
    database.init_db()
    yield


def test_deferred_status_is_allowed(temp_db):
    conn = database.get_connection()
    conn.execute("PRAGMA foreign_keys=OFF")
    conn.execute("INSERT INTO victims (incident_id, status) VALUES (-999, 'Deferred')")
    conn.commit()
    row = conn.execute("SELECT status FROM victims WHERE incident_id=-999").fetchone()
    conn.close()
    assert row["status"] == "Deferred"


def test_override_event_types_are_allowed(temp_db):
    conn = database.get_connection()
    conn.execute("PRAGMA foreign_keys=OFF")
    for evt in ("OVERRIDE_PAUSE", "OVERRIDE_RESUME"):
        conn.execute(
            "INSERT INTO dispatch_events (incident_id, event_type, message) VALUES (-999, ?, 'test')",
            (evt,),
        )
    conn.commit()
    count = conn.execute("SELECT COUNT(*) FROM dispatch_events WHERE incident_id=-999").fetchone()[0]
    conn.close()
    assert count == 2


def test_invalid_victim_status_is_rejected(temp_db):
    conn = database.get_connection()
    conn.execute("PRAGMA foreign_keys=OFF")
    with pytest.raises(Exception):
        conn.execute("INSERT INTO victims (incident_id, status) VALUES (-999, 'INVALID_STATUS')")
    conn.close()
