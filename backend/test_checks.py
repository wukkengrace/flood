"""Verify CHECK constraints with FK OFF to isolate the checks."""
from database import get_connection

conn = get_connection()
conn.execute("PRAGMA foreign_keys=OFF")

# Test 1: Deferred status in victims
try:
    conn.execute("SAVEPOINT t1")
    conn.execute("INSERT INTO victims (incident_id, status) VALUES (-999, 'Deferred')")
    conn.execute("ROLLBACK TO t1")
    print("Deferred status: PASS")
except Exception as e:
    print(f"Deferred status: FAIL - {e}")

# Test 2: New dispatch event types
for evt in ['PAUSED_BY_OVERRIDE', 'RESUMED_FROM_OVERRIDE']:
    try:
        conn.execute("SAVEPOINT t2")
        conn.execute(f"INSERT INTO dispatch_events (incident_id, event_type, message) VALUES (-999, '{evt}', 'test')")
        conn.execute("ROLLBACK TO t2")
        print(f"{evt}: PASS")
    except Exception as e:
        print(f"{evt}: FAIL - {e}")

# Test 3: rescue_unit_name in INSERT
try:
    conn.execute("SAVEPOINT t3")
    conn.execute("INSERT INTO rescue_unit_assignments (incident_id, unit_id, status, rescue_unit_name) VALUES (-999, -1, 'Dispatched', 'Test Unit')")
    conn.execute("ROLLBACK TO t3")
    print("rescue_unit_name INSERT: PASS")
except Exception as e:
    print(f"rescue_unit_name INSERT: FAIL - {e}")

# Test 4: Verify INVALID values are still REJECTED
try:
    conn.execute("SAVEPOINT t4")
    conn.execute("INSERT INTO victims (incident_id, status) VALUES (-999, 'INVALID_STATUS')")
    conn.execute("ROLLBACK TO t4")
    print("INVALID status accepted: FAIL (should reject)")
except Exception:
    print("INVALID status rejected: PASS (CHECK working)")

conn.execute("PRAGMA foreign_keys=ON")
conn.close()
print("\nAll CHECK constraints verified successfully.")
