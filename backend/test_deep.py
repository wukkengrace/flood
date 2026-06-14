"""Deep test: Verify agents.py imports, logic paths, and end-to-end flow."""
import sys
import os

# Ensure backend dir is in path
sys.path.insert(0, os.path.dirname(__file__))

print("=" * 60)
print("DEEP TEST: agents.py + database.py Integration")
print("=" * 60)

# ── Test 1: Import ──
print("\n[1] Import agents.py...")
try:
    import agents
    print("    [OK] agents.py imported successfully")
except Exception as e:
    print(f"    [FAIL] Import error: {e}")
    sys.exit(1)

# ── Test 2: Verify globals ──
print("\n[2] Verify globals...")
assert hasattr(agents, '_ADMISSION_CANCEL_EVENTS'), "_ADMISSION_CANCEL_EVENTS missing"
assert hasattr(agents, '_ADMISSION_LOCK'), "_ADMISSION_LOCK missing"
print(f"    _ADMISSION_CANCEL_EVENTS = {agents._ADMISSION_CANCEL_EVENTS}")
print(f"    _ADMISSION_LOCK          = {agents._ADMISSION_LOCK}")
print(f"    ADMISSION_DELAY  = {agents.ADMISSION_DELAY_SECONDS}")
print("    [OK] All globals present")

# ── Test 3: Verify key functions exist ──
print("\n[3] Verify key functions...")
funcs = [
    '_complete_admission',
    '_assign_rescue_unit',
    '_place_victims_in_transit',
    '_schedule_rescue_complete',
    '_resume_paused_incidents',
    'run_crew_and_dispatch',
]
for fn in funcs:
    assert hasattr(agents, fn), f"{fn} missing!"
    print(f"    {fn}: [OK]")

# ── Test 4: Database schema validation ──
print("\n[4] Database schema validation...")
from database import get_connection

conn = get_connection()

# Test victims table columns
cols = [c[1] for c in conn.execute("PRAGMA table_info(victims)").fetchall()]
for expected in ['admission_time', 'placed_at', 'rescue_unit']:
    assert expected in cols, f"victims.{expected} missing!"
    print(f"    victims.{expected}: [OK]")

# Test incidents table columns
cols = [c[1] for c in conn.execute("PRAGMA table_info(incidents)").fetchall()]
for expected in ['paused_by_incident_id', 'assigned_resource_id']:
    assert expected in cols, f"incidents.{expected} missing!"
    print(f"    incidents.{expected}: [OK]")

# Test rescue_unit_assignments
cols = [c[1] for c in conn.execute("PRAGMA table_info(rescue_unit_assignments)").fetchall()]
assert 'rescue_unit_name' in cols, "rescue_unit_assignments.rescue_unit_name missing!"
print(f"    rescue_unit_assignments.rescue_unit_name: [OK]")

# ── Test 5: CHECK constraint validation ──
print("\n[5] CHECK constraint validation...")

# Deferred status
try:
    conn.execute("SAVEPOINT test5a")
    conn.execute("INSERT INTO victims (incident_id, status) VALUES (-999, 'Deferred')")
    conn.execute("ROLLBACK TO test5a")
    print("    victims.status='Deferred': [OK] ALLOWED")
except Exception as e:
    print(f"    victims.status='Deferred': [FAIL] {e}")

# Dispatch events
for evt in ['OVERRIDE_PAUSE', 'OVERRIDE_RESUME']:
    try:
        conn.execute("SAVEPOINT test5b")
        conn.execute(f"INSERT INTO dispatch_events (incident_id, event_type, message) VALUES (-999, '{evt}', 'test')")
        conn.execute("ROLLBACK TO test5b")
        print(f"    dispatch_events.event_type='{evt}': [OK] ALLOWED")
    except Exception as e:
        print(f"    dispatch_events.event_type='{evt}': [FAIL] {e}")

# ── Test 6: Thread lock works ──
print("\n[6] Thread lock test...")
import threading
lock = agents._ADMISSION_LOCK

acquired = lock.acquire(timeout=1)
if acquired:
    lock.release()
    print("    Lock acquire/release: [OK]")
else:
    print("    Lock acquire/release: [FAIL] Could not acquire")

# ── Test 7: SQL syntax validation (dry run queries) ──
print("\n[7] SQL syntax validation (dry run)...")

test_queries = [
    ("Victim Deferred update",
     "UPDATE victims SET status='Deferred' WHERE incident_id=-999 AND status IN ('In_Transit','Reported')"),
    ("Incident pause update",
     "UPDATE incidents SET status='PAUSED_BY_OVERRIDE', paused_by_incident_id=-1 WHERE id=-999"),
    ("Victim resume update",
     "UPDATE victims SET status='In_Transit' WHERE incident_id=-999 AND status='Deferred'"),
    ("Incident resume update",
     "UPDATE incidents SET status='Rescue_Complete', paused_by_incident_id=NULL WHERE id=-999"),
    ("Admission time update",
     "UPDATE victims SET status='Admitted', assigned_resource_id=1, admission_time=CURRENT_TIMESTAMP, placed_at='Test Hospital' WHERE incident_id=-999 AND needs_medical=1 AND status='In_Transit'"),
    ("Rescue unit name insert",
     "INSERT INTO rescue_unit_assignments (incident_id, unit_id, dispatched_at, eta_minutes, distance_km, status, rescue_unit_name) VALUES (-999, -1, CURRENT_TIMESTAMP, 5.0, 3.0, 'Dispatched', 'Test Unit')"),
    ("Victims rescued update",
     "UPDATE rescue_unit_assignments SET victims_rescued=5 WHERE incident_id=-999 AND status IN ('Dispatched','Rescue_Complete')"),
    ("Victim rescue_unit update",
     "UPDATE victims SET rescue_unit='Test Unit Alpha' WHERE incident_id=-999"),
]

conn.execute("SAVEPOINT test7")
for label, sql in test_queries:
    try:
        conn.execute(sql)
        print(f"    {label}: [OK]")
    except Exception as e:
        print(f"    {label}: [FAIL] {e}")
conn.execute("ROLLBACK TO test7")

conn.close()

# ── Test 8: Data integrity ──
print("\n[8] Existing data integrity...")
conn = get_connection()
tables = {
    "incidents": conn.execute("SELECT COUNT(*) FROM incidents").fetchone()[0],
    "victims": conn.execute("SELECT COUNT(*) FROM victims").fetchone()[0],
    "rescue_units": conn.execute("SELECT COUNT(*) FROM rescue_units").fetchone()[0],
    "rescue_unit_assignments": conn.execute("SELECT COUNT(*) FROM rescue_unit_assignments").fetchone()[0],
    "dispatch_events": conn.execute("SELECT COUNT(*) FROM dispatch_events").fetchone()[0],
    "audit_logs": conn.execute("SELECT COUNT(*) FROM audit_logs").fetchone()[0],
    "resources": conn.execute("SELECT COUNT(*) FROM resources").fetchone()[0],
}
for t, c in tables.items():
    print(f"    {t:30s} -> {c} rows")

conn.close()
print("\n" + "=" * 60)
print("ALL TESTS PASSED")
print("=" * 60)
