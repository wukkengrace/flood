"""
test_production_fixes.py — regression tests for the production-review fixes D1–D6.

D1  admin auth gate (require_admin)
D2  server-side Aadhaar masking on /api/victims, /api/incidents, /api/audit
D3  claim_beds shortfall path is atomic (no negative capacity under contention)
D4  _get_deployed_unit scores active missions from the FULL incident row
D5  recover_inflight_incidents re-queues / re-admits orphaned incidents
D6  _place_victims_priority cascade prefers same-type resources

All DB tests run against an ISOLATED temp database (monkeypatched DB_PATH).
"""
import sys, os, threading
sys.path.insert(0, os.path.dirname(__file__))

import pytest
from fastapi import HTTPException

import database


@pytest.fixture
def temp_db(tmp_path, monkeypatch):
    monkeypatch.setattr(database, "DB_PATH", str(tmp_path / "prod.db"))
    database.init_db()
    yield


# ══════════════════════════════════════════════════════════════════════════════
# D3 — claim_beds shortfall atomicity
# ══════════════════════════════════════════════════════════════════════════════

def _mk_resource(cap):
    conn = database.get_connection()
    rid = conn.execute(
        "INSERT INTO resources (name, type, cap_total, cap_avail, lat, lon, status) "
        "VALUES ('R','Hospital',?,?,8.5,76.9,'Active')", (cap, cap)).lastrowid
    conn.commit(); conn.close()
    return rid


def test_claim_beds_shortfall_never_negative(temp_db):
    # Two claimers race the SHORTFALL path (each wants 5, only 3 exist). A
    # barrier maximises overlap. The old SELECT-then-blind-decrement could let
    # both read avail=3 and both subtract -> negative capacity; the guarded
    # per-bed decrement makes that impossible.
    rid = _mk_resource(3)
    barrier = threading.Barrier(2)
    got = []
    lock = threading.Lock()

    def claimer():
        barrier.wait()
        n = database.claim_beds(rid, 5)
        with lock:
            got.append(n)

    ts = [threading.Thread(target=claimer) for _ in range(2)]
    for t in ts: t.start()
    for t in ts: t.join()

    conn = database.get_connection()
    row = conn.execute("SELECT cap_avail, status FROM resources WHERE id=?", (rid,)).fetchone()
    conn.close()
    assert sum(got) == 3, got                       # exactly the beds that existed
    assert row["cap_avail"] == 0, dict(row)         # never negative
    assert row["status"] == "Full"


def test_claim_beds_normal_paths_unchanged(temp_db):
    rid = _mk_resource(10)
    assert database.claim_beds(rid, 4) == 4         # fast path
    assert database.claim_beds(rid, 6) == 6         # exact remainder
    assert database.claim_beds(rid, 1) == 0         # empty
    assert database.claim_beds(rid, 0) == 0         # no-op guard


# ══════════════════════════════════════════════════════════════════════════════
# D4 — override picker scores the full active mission
# ══════════════════════════════════════════════════════════════════════════════

def test_deployed_unit_scores_full_mission(temp_db):
    import agents, env_alerts
    from priority_engine import engine
    conn = database.get_connection()
    iid = conn.execute(
        "INSERT INTO incidents (phone, severity, priority, medical_cnt, total_victims, "
        "child_cnt, emergency_type, flood_level, lat, lon, status) "
        "VALUES ('1','High','ULTRA_PRIORITY',5,30,4,'Flood',3,8.51,76.95,'Dispatched')"
    ).lastrowid
    conn.execute(
        "INSERT INTO rescue_units (name, unit_type, boat_type, crew_size, victim_capacity, "
        "status, current_incident_id, base_lat, base_lon) "
        "VALUES ('N1','NDRF','OBM_Boat',6,18,'Deployed',?,8.51,76.95)", (iid,))
    conn.commit(); conn.close()

    unit = agents._get_deployed_unit("NDRF", 8.52, 76.96)
    assert unit is not None

    # The picker's score must equal the engine's score of the FULL mission …
    full = {"severity": "High", "emergency_type": "Flood", "flood_level": 3,
            "medical_cnt": 5, "total_victims": 30, "priority": "ULTRA_PRIORITY",
            "child_cnt": 4, "is_disability": 0, "is_lgbtq": 0,
            "env_hazard": env_alerts.env_hazard_for(8.51, 76.95)}
    expected, _ = engine.score_incident(full)
    assert unit["active_score"] == expected, (unit["active_score"], expected)

    # … and be materially higher than the old collapsed (~1 victim, no ULTRA) view.
    collapsed = {"severity": "High", "emergency_type": "Flood", "flood_level": 3,
                 "medical_cnt": 5, "is_disability": 0, "is_lgbtq": 0}
    old_score, _ = engine.score_incident(collapsed)
    assert unit["active_score"] > old_score, (unit["active_score"], old_score)


# ══════════════════════════════════════════════════════════════════════════════
# D6 — cascade prefers same-type resources
# ══════════════════════════════════════════════════════════════════════════════

def test_cascade_prefers_same_type_hospital(temp_db):
    import agents
    conn = database.get_connection()
    near_hosp = conn.execute(
        "INSERT INTO resources (name,type,cap_total,cap_avail,lat,lon,status) "
        "VALUES ('Hosp-Near','Hospital',1,1,8.50,76.90,'Active')").lastrowid
    conn.execute(  # nearest overflow candidate is a SHELTER — must be skipped
        "INSERT INTO resources (name,type,cap_total,cap_avail,lat,lon,status) "
        "VALUES ('Shelter-Near','Shelter',5,5,8.501,76.901,'Active')")
    conn.execute(  # same-type hospital is farther but must win the overflow
        "INSERT INTO resources (name,type,cap_total,cap_avail,lat,lon,status) "
        "VALUES ('Hosp-Far','Hospital',5,5,8.60,76.90,'Active')")
    iid = conn.execute(
        "INSERT INTO incidents (phone,severity,lat,lon,status) "
        "VALUES ('1','Critical',8.50,76.90,'Rescue_Complete')").lastrowid
    conn.executemany(
        "INSERT INTO victims (incident_id,needs_medical,severity,status) VALUES (?,?,?,'In_Transit')",
        [(iid, 1, "Critical"), (iid, 1, "High")])
    conn.commit(); conn.close()

    placed, deferred = agents._place_victims_priority(iid, near_hosp, lambda m: None)
    assert (placed, deferred) == (2, 0)
    conn = database.get_connection()
    dests = {r["placed_at"] for r in conn.execute(
        "SELECT placed_at FROM victims WHERE incident_id=?", (iid,)).fetchall()}
    conn.close()
    assert dests == {"Hosp-Near", "Hosp-Far"}, dests   # medical overflow NOT sent to the nearer shelter


def test_cascade_cross_type_still_last_resort(temp_db):
    import agents
    conn = database.get_connection()
    hosp = conn.execute(
        "INSERT INTO resources (name,type,cap_total,cap_avail,lat,lon,status) "
        "VALUES ('Hosp-Only','Hospital',1,1,8.50,76.90,'Active')").lastrowid
    conn.execute(
        "INSERT INTO resources (name,type,cap_total,cap_avail,lat,lon,status) "
        "VALUES ('Shelter-Backstop','Shelter',5,5,8.51,76.91,'Active')")
    iid = conn.execute(
        "INSERT INTO incidents (phone,severity,lat,lon,status) "
        "VALUES ('1','Critical',8.50,76.90,'Rescue_Complete')").lastrowid
    conn.executemany(
        "INSERT INTO victims (incident_id,needs_medical,severity,status) VALUES (?,?,?,'In_Transit')",
        [(iid, 1, "Critical"), (iid, 1, "High")])
    conn.commit(); conn.close()

    placed, deferred = agents._place_victims_priority(iid, hosp, lambda m: None)
    # With no other hospital anywhere, the shelter still beats deferral.
    assert (placed, deferred) == (2, 0)


# ══════════════════════════════════════════════════════════════════════════════
# D2 — server-side Aadhaar masking
# ══════════════════════════════════════════════════════════════════════════════

RAW_AADHAAR = "123456789012"


def test_victims_and_incidents_and_audit_mask_aadhaar(temp_db):
    import main
    conn = database.get_connection()
    iid = conn.execute(
        "INSERT INTO incidents (phone, aadhar_id, severity, lat, lon, status) "
        "VALUES ('9', ?, 'High', 8.51, 76.95, 'Pending')", (RAW_AADHAAR,)).lastrowid
    conn.execute(
        "INSERT INTO victims (incident_id, aadhar_id, needs_medical, severity, status) "
        "VALUES (?,?,1,'High','Reported')", (iid, RAW_AADHAAR))
    conn.execute(
        "INSERT INTO audit_logs (incident_id, aadhar_id, agent, decision, reasoning) "
        "VALUES (?,?,'Strategy Lead','APPROVED','test')", (iid, RAW_AADHAAR))
    conn.commit(); conn.close()

    masked = "XXXX-XXXX-9012"
    for payload in (main.get_victims(), main.get_incidents(), main.get_audit()):
        blob = str(payload)
        assert RAW_AADHAAR not in blob, "raw Aadhaar leaked in API payload"
    assert main.get_victims()[0]["aadhar_id"] == masked
    assert main.get_incidents()[0]["aadhar_id"] == masked
    assert main.get_audit()[0]["aadhar_id"] == masked


# ══════════════════════════════════════════════════════════════════════════════
# D1 — admin auth gate
# ══════════════════════════════════════════════════════════════════════════════

def test_require_admin_gate(monkeypatch):
    import main
    # Demo mode: key unset -> open.
    monkeypatch.setattr(main, "ADMIN_API_KEY", "")
    assert main.require_admin(x_admin_key="") is None

    # Enforced mode: wrong / missing key -> 401; right key -> pass.
    monkeypatch.setattr(main, "ADMIN_API_KEY", "sekrit")
    with pytest.raises(HTTPException) as e:
        main.require_admin(x_admin_key="wrong")
    assert e.value.status_code == 401
    with pytest.raises(HTTPException):
        main.require_admin(x_admin_key="")
    assert main.require_admin(x_admin_key="sekrit") is None


# ══════════════════════════════════════════════════════════════════════════════
# D5 — restart recovery sweep
# ══════════════════════════════════════════════════════════════════════════════

def test_recover_inflight_incidents(temp_db, monkeypatch):
    import agents
    monkeypatch.setattr(agents, "ADMISSION_DELAY_SECONDS", 0)  # don't park 300s threads
    conn = database.get_connection()
    # Orphaned mid-dispatch (its mission thread died with the old process).
    d_iid = conn.execute(
        "INSERT INTO incidents (phone,severity,emergency_type,flood_level,lat,lon,status) "
        "VALUES ('1','High','Flood',3,8.51,76.95,'Dispatched')").lastrowid
    # Orphaned mid-admission.
    a_iid = conn.execute(
        "INSERT INTO incidents (phone,severity,emergency_type,flood_level,lat,lon,status) "
        "VALUES ('2','High','Flood',3,8.51,76.95,'Rescue_Complete')").lastrowid
    conn.commit(); conn.close()

    requeued, readmitted = agents.recover_inflight_incidents()
    assert (requeued, readmitted) == (1, 1)

    conn = database.get_connection()
    d_status = conn.execute("SELECT status FROM incidents WHERE id=?", (d_iid,)).fetchone()["status"]
    resume_evt = conn.execute(
        "SELECT COUNT(*) FROM dispatch_events WHERE incident_id=? AND event_type='OVERRIDE_RESUME'",
        (a_iid,)).fetchone()[0]
    requeue_evt = conn.execute(
        "SELECT COUNT(*) FROM dispatch_events WHERE incident_id=? AND event_type='TRIAGE_COMPLETE'",
        (d_iid,)).fetchone()[0]
    conn.close()
    assert d_status == "Pending", d_status          # re-queued for dispatch
    assert resume_evt == 1                          # admission restarted via resume machinery
    assert requeue_evt == 1                         # recovery audit-trailed


def test_recover_noop_on_clean_db(temp_db):
    import agents
    assert agents.recover_inflight_incidents() == (0, 0)


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
