"""
test_admission_priority.py — priority-aware bed admission under saturation.

Exercises agents._place_victims_priority directly (no admission timer) against an
ISOLATED temp database: highest-acuity victims get scarce beds, overflow cascades
to the next-nearest resource, and the rest are marked 'Deferred' (not falsely
Admitted).
"""
import sys, os
sys.path.insert(0, os.path.dirname(__file__))

import pytest
import database


@pytest.fixture
def temp_db(tmp_path, monkeypatch):
    monkeypatch.setattr(database, "DB_PATH", str(tmp_path / "admit.db"))
    database.init_db()
    yield


def _add_resource(name, type_, cap, lat, lon):
    conn = database.get_connection()
    rid = conn.execute(
        "INSERT INTO resources (name, type, cap_total, cap_avail, lat, lon, status) "
        "VALUES (?,?,?,?,?,?, 'Active')", (name, type_, cap, cap, lat, lon)
    ).lastrowid
    conn.commit(); conn.close()
    return rid


def _add_incident(lat, lon):
    conn = database.get_connection()
    iid = conn.execute(
        "INSERT INTO incidents (phone, severity, lat, lon, status) "
        "VALUES ('1','Critical',?,?, 'Rescue_Complete')", (lat, lon)
    ).lastrowid
    conn.commit(); conn.close()
    return iid


def _add_victims(iid, specs):
    # specs: list of (needs_medical, severity)
    conn = database.get_connection()
    conn.executemany(
        "INSERT INTO victims (incident_id, needs_medical, severity, status) "
        "VALUES (?,?,?, 'In_Transit')",
        [(iid, m, s) for (m, s) in specs])
    conn.commit(); conn.close()


def _victims(iid):
    conn = database.get_connection()
    rows = [dict(r) for r in conn.execute(
        "SELECT severity, status, placed_at FROM victims WHERE incident_id=?", (iid,)).fetchall()]
    conn.close()
    return rows


def test_scarce_beds_admit_critical_defer_low(temp_db):
    import agents
    r1 = _add_resource("Hosp-A", "Hospital", 2, 8.5, 76.9)
    iid = _add_incident(8.5, 76.9)
    _add_victims(iid, [(1, "Critical"), (1, "Critical"), (1, "Low"), (1, "Low")])

    placed, deferred = agents._place_victims_priority(iid, r1, lambda m: None)
    assert (placed, deferred) == (2, 2), (placed, deferred)

    vs = _victims(iid)
    crit = [v for v in vs if v["severity"] == "Critical"]
    low = [v for v in vs if v["severity"] == "Low"]
    assert all(v["status"] == "Admitted" for v in crit), crit        # critical got beds
    assert all(v["status"] == "Deferred" for v in low), low          # low deferred, not faked

    conn = database.get_connection()
    cap = conn.execute("SELECT cap_avail, status FROM resources WHERE id=?", (r1,)).fetchone()
    conn.close()
    assert cap["cap_avail"] == 0 and cap["status"] == "Full", dict(cap)


def test_overflow_cascades_to_next_resource(temp_db):
    import agents
    near = _add_resource("Hosp-Near", "Hospital", 1, 8.50, 76.90)   # 1 bed, closest
    far = _add_resource("Hosp-Far", "Hospital", 5, 8.60, 76.90)     # 5 beds, farther
    iid = _add_incident(8.50, 76.90)
    _add_victims(iid, [(1, "Critical"), (1, "High"), (1, "Medium")])

    placed, deferred = agents._place_victims_priority(iid, near, lambda m: None)
    assert (placed, deferred) == (3, 0), (placed, deferred)

    vs = {v["severity"]: v for v in _victims(iid)}
    assert vs["Critical"]["placed_at"] == "Hosp-Near"               # closest bed -> most acute
    assert vs["High"]["placed_at"] == "Hosp-Far"                    # overflow re-routed
    assert vs["Medium"]["placed_at"] == "Hosp-Far"
    assert all(v["status"] in ("Admitted",) for v in vs.values())


def test_all_full_everyone_deferred(temp_db):
    import agents
    r0 = _add_resource("Hosp-Full", "Hospital", 0, 8.5, 76.9)       # zero capacity
    iid = _add_incident(8.5, 76.9)
    _add_victims(iid, [(1, "Critical"), (1, "Low")])

    placed, deferred = agents._place_victims_priority(iid, r0, lambda m: None)
    assert (placed, deferred) == (0, 2), (placed, deferred)
    assert all(v["status"] == "Deferred" for v in _victims(iid))


def test_no_victim_left_in_transit_invariant(temp_db):
    import agents
    r1 = _add_resource("Hosp", "Hospital", 3, 8.5, 76.9)
    iid = _add_incident(8.5, 76.9)
    _add_victims(iid, [(1, "Critical"), (1, "High"), (1, "Medium"), (1, "Low"), (1, "Low")])

    placed, deferred = agents._place_victims_priority(iid, r1, lambda m: None)
    vs = _victims(iid)
    # Every victim ends in a terminal admission state — none stuck In_Transit.
    assert not any(v["status"] == "In_Transit" for v in vs), vs
    assert placed + deferred == len(vs)
    assert placed == 3 and deferred == 2                            # only 3 beds


def test_concurrent_admission_never_overallocates(temp_db):
    # STRESS: 20 incidents x 3 victims (60) race for 10 beds across many threads.
    # The atomic claim_beds must guarantee exactly 10 admitted, 50 deferred, and
    # capacity never goes negative — no over-allocation under contention.
    import agents, threading
    cap = 10
    r1 = _add_resource("Hosp", "Hospital", cap, 8.5, 76.9)
    iids = []
    for _ in range(20):
        iid = _add_incident(8.5, 76.9)
        _add_victims(iid, [(1, "High")] * 3)
        iids.append(iid)

    results = []
    lock = threading.Lock()

    def worker(iid):
        r = agents._place_victims_priority(iid, r1, lambda m: None)
        with lock:
            results.append(r)

    threads = [threading.Thread(target=worker, args=(i,)) for i in iids]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    conn = database.get_connection()
    avail = conn.execute("SELECT cap_avail FROM resources WHERE id=?", (r1,)).fetchone()["cap_avail"]
    admitted = conn.execute("SELECT COUNT(*) FROM victims WHERE status IN ('Admitted','Sheltered')").fetchone()[0]
    deferred = conn.execute("SELECT COUNT(*) FROM victims WHERE status='Deferred'").fetchone()[0]
    in_transit = conn.execute("SELECT COUNT(*) FROM victims WHERE status='In_Transit'").fetchone()[0]
    conn.close()

    assert avail == 0, avail                        # fully consumed, never negative
    assert admitted == cap, admitted                # EXACTLY the beds — no over-allocation
    assert deferred == 60 - cap, deferred
    assert in_transit == 0, in_transit              # nobody stuck mid-admission
    assert sum(p for p, _ in results) == cap        # placed count agrees with capacity


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
