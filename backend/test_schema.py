"""Deep test: verify schema migrations and data integrity."""
import sqlite3
import os

DB_PATH = os.path.join(os.path.dirname(__file__), "sentinel.db")
conn = sqlite3.connect(DB_PATH)
conn.row_factory = sqlite3.Row

print("=" * 60)
print("SCHEMA VERIFICATION FOR sentinel.db")
print("=" * 60)

# ── 1. Victims table ─────────────────────────────────────────
print("\n=== VICTIMS TABLE COLUMNS ===")
cols = conn.execute("PRAGMA table_info(victims)").fetchall()
victim_cols = []
for c in cols:
    victim_cols.append(c[1])
    print(f"  {c[1]:25s} {c[2]:15s} default={c[4]}")

expected_victim_cols = ["admission_time", "placed_at", "rescue_unit"]
for ec in expected_victim_cols:
    status = "[OK] PRESENT" if ec in victim_cols else "[X] MISSING"
    print(f"  > {ec}: {status}")

# Check if Deferred is allowed
print("\n=== VICTIMS STATUS CHECK ===")
try:
    conn.execute("INSERT INTO victims (incident_id, status) VALUES (-999, 'Deferred')")
    conn.execute("DELETE FROM victims WHERE incident_id = -999")
    print("  Deferred status: [OK] ALLOWED")
except Exception as e:
    print(f"  Deferred status: [X] BLOCKED ({e})")

# ── 2. Incidents table ────────────────────────────────────────
print("\n=== INCIDENTS TABLE COLUMNS ===")
cols = conn.execute("PRAGMA table_info(incidents)").fetchall()
incident_cols = []
for c in cols:
    incident_cols.append(c[1])
    print(f"  {c[1]:25s} {c[2]:15s} default={c[4]}")

expected_inc_cols = ["paused_by_override", "displaced_by_id", "assigned_resource_id"]
for ec in expected_inc_cols:
    status = "[OK] PRESENT" if ec in incident_cols else "[X] MISSING"
    print(f"  > {ec}: {status}")

# ── 3. Rescue Unit Assignments ────────────────────────────────
print("\n=== RESCUE_UNIT_ASSIGNMENTS COLUMNS ===")
cols = conn.execute("PRAGMA table_info(rescue_unit_assignments)").fetchall()
rua_cols = []
for c in cols:
    rua_cols.append(c[1])
    print(f"  {c[1]:25s} {c[2]:15s} default={c[4]}")

status = "[OK] PRESENT" if "rescue_unit_name" in rua_cols else "[X] MISSING"
print(f"  > rescue_unit_name: {status}")

# ── 4. Dispatch Events CHECK ─────────────────────────────────
print("\n=== DISPATCH_EVENTS CHECK CONSTRAINT ===")
for evt in ["PAUSED_BY_OVERRIDE", "RESUMED_FROM_OVERRIDE"]:
    try:
        conn.execute(f"INSERT INTO dispatch_events (incident_id, event_type, message) VALUES (-999, '{evt}', 'test')")
        conn.execute("DELETE FROM dispatch_events WHERE incident_id = -999")
        print(f"  {evt}: [OK] ALLOWED")
    except Exception as e:
        print(f"  {evt}: [X] BLOCKED ({e})")

# ── 5. Existing data integrity ────────────────────────────────
print("\n=== DATA INTEGRITY ===")
for table in ["incidents", "victims", "rescue_units", "rescue_unit_assignments", "dispatch_events", "audit_logs", "resources"]:
    try:
        count = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
        print(f"  {table:30s} -> {count} rows")
    except Exception as e:
        print(f"  {table:30s} -> ERROR: {e}")

conn.close()
print("\n[OK] Schema verification complete.")
