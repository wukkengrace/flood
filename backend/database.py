"""
database.py — SQLite schema for Sentinel-AI v2.0
Thiruvananthapuram (TVM) focused.
"""

import sqlite3
import os

DB_PATH = os.path.join(os.path.dirname(__file__), "sentinel.db")


def get_connection():
    """Return a SQLite connection with row_factory for dict-like access."""
    conn = sqlite3.connect(DB_PATH, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


<<<<<<< HEAD
# ══════════════════════════════════════════════════════════════════════════════
# SCHEMA MIGRATIONS — handles existing databases idempotently
# ══════════════════════════════════════════════════════════════════════════════

def _apply_schema_migrations(conn):
    """
    Apply schema migrations for existing databases. Idempotent.
    Handles column additions, CHECK constraint upgrades, and column renames.
    Called after executescript() in init_db().
    """
    def _has_column(table, column):
        cols = conn.execute(f"PRAGMA table_info({table})").fetchall()
        return any(c[1] == column for c in cols)

    def _has_table(table):
        return conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
        ).fetchone() is not None

    # Temporarily disable FK checks for migration safety
    conn.execute("PRAGMA foreign_keys=OFF")

    # ── Migration A: victims table ────────────────────────────────────────────
    #   - Rename placed_at (DATETIME) → admission_time
    #   - Add placed_at (TEXT) for resource name
    #   - Add rescue_unit (TEXT) for rescue unit name
    #   - Add 'Deferred' to status CHECK constraint
    if _has_table('victims'):
        needs_recreate = False

        # Check if old placed_at (DATETIME) needs renaming to admission_time
        if _has_column('victims', 'placed_at') and not _has_column('victims', 'admission_time'):
            needs_recreate = True

        # Check if 'Deferred' is already allowed in status CHECK
        if not needs_recreate:
            try:
                conn.execute("SAVEPOINT _mig_test_v")
                conn.execute("INSERT INTO victims (incident_id, status) VALUES (-999, 'Deferred')")
                conn.execute("DELETE FROM victims WHERE incident_id = -999")
                conn.execute("RELEASE _mig_test_v")
            except Exception:
                try:
                    conn.execute("ROLLBACK TO _mig_test_v")
                except Exception:
                    pass
                needs_recreate = True

        if needs_recreate:
            try:
                has_old_placed_at = _has_column('victims', 'placed_at') and not _has_column('victims', 'admission_time')

                conn.execute("ALTER TABLE victims RENAME TO _victims_old")
                conn.execute("""
                    CREATE TABLE victims (
                        id                  INTEGER PRIMARY KEY AUTOINCREMENT,
                        incident_id         INTEGER NOT NULL,
                        name                TEXT,
                        phone               TEXT,
                        aadhar_id           TEXT,
                        gender              TEXT    CHECK(gender IN ('Male','Female','Child')),
                        needs_medical       INTEGER DEFAULT 0,
                        is_lgbtq            INTEGER DEFAULT 0,
                        is_disability       INTEGER DEFAULT 0,
                        severity            TEXT    DEFAULT 'Low' CHECK(severity IN ('Critical','High','Medium','Low')),
                        status              TEXT    DEFAULT 'Reported' CHECK(status IN
                                                ('Reported','Evacuated','In_Transit','Admitted','Sheltered','Deferred')),
                        assigned_resource_id INTEGER,
                        admission_time      DATETIME,
                        placed_at           TEXT,
                        rescue_unit         TEXT,
                        FOREIGN KEY (incident_id) REFERENCES incidents(id),
                        FOREIGN KEY (assigned_resource_id) REFERENCES resources(id)
                    )
                """)

                if has_old_placed_at:
                    # Old placed_at (DATETIME) → admission_time, new placed_at (TEXT) starts empty
                    conn.execute("""
                        INSERT INTO victims (id, incident_id, name, phone, aadhar_id, gender,
                            needs_medical, is_lgbtq, is_disability, severity, status,
                            assigned_resource_id, admission_time)
                        SELECT id, incident_id, name, phone, aadhar_id, gender,
                            needs_medical, is_lgbtq, is_disability, severity, status,
                            assigned_resource_id, placed_at
                        FROM _victims_old
                    """)
                else:
                    # admission_time may already exist — copy common columns dynamically
                    src_cols = [c[1] for c in conn.execute("PRAGMA table_info(_victims_old)").fetchall()]
                    target_cols = ['id','incident_id','name','phone','aadhar_id','gender',
                                   'needs_medical','is_lgbtq','is_disability','severity','status',
                                   'assigned_resource_id','admission_time','placed_at','rescue_unit']
                    common = [c for c in src_cols if c in target_cols]
                    cols_str = ', '.join(common)
                    conn.execute(f"INSERT INTO victims ({cols_str}) SELECT {cols_str} FROM _victims_old")

                conn.execute("DROP TABLE _victims_old")
                print("[Migration] victims table upgraded (Deferred status, admission_time, placed_at, rescue_unit)")
            except Exception as e:
                print(f"[Migration] victims migration failed: {e}")
                try:
                    conn.execute("DROP TABLE IF EXISTS victims")
                    conn.execute("ALTER TABLE _victims_old RENAME TO victims")
                except Exception:
                    pass
        else:
            # Table CHECK is fine — just add missing columns
            for col, defn in [
                ("admission_time", "DATETIME"),
                ("placed_at", "TEXT"),
                ("rescue_unit", "TEXT"),
            ]:
                if not _has_column('victims', col):
                    try:
                        conn.execute(f"ALTER TABLE victims ADD COLUMN {col} {defn}")
                    except Exception:
                        pass

    # ── Migration B: incidents table ──────────────────────────────────────────
    if _has_table('incidents'):
        for col, defn in [
            ("paused_by_override", "INTEGER DEFAULT 0"),
            ("displaced_by_id", "INTEGER DEFAULT NULL"),
            ("assigned_resource_id", "INTEGER DEFAULT NULL"),
        ]:
            if not _has_column('incidents', col):
                try:
                    conn.execute(f"ALTER TABLE incidents ADD COLUMN {col} {defn}")
                except Exception:
                    pass

    # ── Migration C: rescue_unit_assignments ──────────────────────────────────
    if _has_table('rescue_unit_assignments'):
        if not _has_column('rescue_unit_assignments', 'rescue_unit_name'):
            try:
                conn.execute("ALTER TABLE rescue_unit_assignments ADD COLUMN rescue_unit_name TEXT")
            except Exception:
                pass

    # ── Migration D: dispatch_events CHECK constraint ─────────────────────────
    #   Add 'PAUSED_BY_OVERRIDE' and 'RESUMED_FROM_OVERRIDE' event types
    if _has_table('dispatch_events'):
        needs_events_recreate = False
        try:
            conn.execute("SAVEPOINT _mig_test_de")
            conn.execute("INSERT INTO dispatch_events (incident_id, event_type, message) VALUES (-999, 'PAUSED_BY_OVERRIDE', 'migration_test')")
            conn.execute("DELETE FROM dispatch_events WHERE incident_id = -999")
            conn.execute("RELEASE _mig_test_de")
        except Exception:
            try:
                conn.execute("ROLLBACK TO _mig_test_de")
            except Exception:
                pass
            needs_events_recreate = True

        if needs_events_recreate:
            try:
                conn.execute("ALTER TABLE dispatch_events RENAME TO _dispatch_events_old")
                conn.execute("""
                    CREATE TABLE dispatch_events (
                        id          INTEGER PRIMARY KEY AUTOINCREMENT,
                        incident_id INTEGER NOT NULL,
                        unit_id     INTEGER,
                        event_type  TEXT    CHECK(event_type IN
                                        ('UNIT_ASSIGNED','DISPATCHED','RESCUE_COMPLETE',
                                         'VICTIM_PLACED','UNIT_RETURNED','FRAUD_ALERT',
                                         'VIP_BLOCKED','ULTRA_PRIORITY','TRIAGE_COMPLETE','OVERRIDE',
                                         'ADMISSION_START','ADMISSION_COMPLETE','SHELTER_FALLBACK',
                                         'PAUSED_BY_OVERRIDE','RESUMED_FROM_OVERRIDE')),
                        message     TEXT    NOT NULL,
                        timestamp   DATETIME DEFAULT CURRENT_TIMESTAMP,
                        FOREIGN KEY (incident_id) REFERENCES incidents(id)
                    )
                """)
                # Copy existing rows (only those with valid event types in new schema)
                conn.execute("""
                    INSERT INTO dispatch_events (id, incident_id, unit_id, event_type, message, timestamp)
                    SELECT id, incident_id, unit_id, event_type, message, timestamp
                    FROM _dispatch_events_old
                """)
                conn.execute("DROP TABLE _dispatch_events_old")
                print("[Migration] dispatch_events upgraded (added PAUSED_BY_OVERRIDE, RESUMED_FROM_OVERRIDE)")
            except Exception as e:
                print(f"[Migration] dispatch_events migration failed: {e}")
                try:
                    conn.execute("DROP TABLE IF EXISTS dispatch_events")
                    conn.execute("ALTER TABLE _dispatch_events_old RENAME TO dispatch_events")
                except Exception:
                    pass

    # Re-enable FK checks
    conn.execute("PRAGMA foreign_keys=ON")
=======
def _apply_schema_migrations(conn):
    """
    Idempotent v2.1 schema migrations.
    Safe to run on both fresh and existing databases.
    """
    # ── Migration A: incidents — add PAUSED_BY_OVERRIDE status + paused_by_incident_id column ──
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='incidents'"
    ).fetchone()
    if row and 'PAUSED_BY_OVERRIDE' not in row[0]:
        conn.execute("ALTER TABLE incidents RENAME TO incidents_v1")
        conn.execute("""
        CREATE TABLE incidents (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            phone           TEXT    NOT NULL,
            victim_name     TEXT,
            aadhar_id       TEXT,
            male_cnt        INTEGER DEFAULT 0,
            female_cnt      INTEGER DEFAULT 0,
            child_cnt       INTEGER DEFAULT 0,
            total_victims   INTEGER DEFAULT 0,
            severity        TEXT    CHECK(severity IN ('Critical','High','Medium','Low')),
            priority        TEXT    DEFAULT 'Standard' CHECK(priority IN ('Standard','ULTRA_PRIORITY')),
            medical_cnt     INTEGER DEFAULT 0,
            shelter_cnt     INTEGER DEFAULT 0,
            is_lgbtq        INTEGER DEFAULT 0,
            is_disability   INTEGER DEFAULT 0,
            fire_hzd        INTEGER DEFAULT 0,
            power_hzd       INTEGER DEFAULT 0,
            emergency_type  TEXT    CHECK(emergency_type IN
                                ('Fire','Electrical','Sewage','Flood','Road','Tree','Other')),
            flood_level     INTEGER DEFAULT 0 CHECK(flood_level BETWEEN 0 AND 5),
            vip_flagged     INTEGER DEFAULT 0,
            extra_comments  TEXT,
            lat             REAL,
            lon             REAL,
            timestamp       DATETIME DEFAULT CURRENT_TIMESTAMP,
            status          TEXT DEFAULT 'Pending'
                                CHECK(status IN ('Pending','Triage_Complete',
                                                 'Dispatched','Rescue_Complete','Resolved',
                                                 'PAUSED_BY_OVERRIDE')),
            paused_by_incident_id INTEGER
        )""")
        conn.execute("""
            INSERT INTO incidents
                (id,phone,victim_name,aadhar_id,male_cnt,female_cnt,child_cnt,total_victims,
                 severity,priority,medical_cnt,shelter_cnt,is_lgbtq,is_disability,
                 fire_hzd,power_hzd,emergency_type,flood_level,vip_flagged,extra_comments,
                 lat,lon,timestamp,status)
            SELECT
                id,phone,victim_name,aadhar_id,male_cnt,female_cnt,child_cnt,total_victims,
                severity,priority,medical_cnt,shelter_cnt,is_lgbtq,is_disability,
                fire_hzd,power_hzd,emergency_type,flood_level,vip_flagged,extra_comments,
                lat,lon,timestamp,status
            FROM incidents_v1
        """)
        conn.execute("DROP TABLE incidents_v1")
        conn.commit()
        print("[DB] Migration A: incidents table updated (PAUSED_BY_OVERRIDE + paused_by_incident_id)")
    else:
        # Fallback: table already has PAUSED_BY_OVERRIDE — just add column if missing
        try:
            conn.execute("ALTER TABLE incidents ADD COLUMN paused_by_incident_id INTEGER")
            conn.commit()
            print("[DB] Migration C: paused_by_incident_id column added")
        except Exception:
            pass  # column already exists

    # ── Migration B: dispatch_events — add OVERRIDE_PAUSE, OVERRIDE_RESUME event types ──
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='dispatch_events'"
    ).fetchone()
    if row and 'OVERRIDE_PAUSE' not in row[0]:
        conn.execute("ALTER TABLE dispatch_events RENAME TO dispatch_events_v1")
        conn.execute("""
        CREATE TABLE dispatch_events (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            incident_id INTEGER NOT NULL,
            unit_id     INTEGER,
            event_type  TEXT    CHECK(event_type IN
                            ('UNIT_ASSIGNED','DISPATCHED','RESCUE_COMPLETE',
                             'VICTIM_PLACED','UNIT_RETURNED','FRAUD_ALERT',
                             'VIP_BLOCKED','ULTRA_PRIORITY','TRIAGE_COMPLETE','OVERRIDE',
                             'ADMISSION_START','ADMISSION_COMPLETE','SHELTER_FALLBACK',
                             'OVERRIDE_PAUSE','OVERRIDE_RESUME')),
            message     TEXT    NOT NULL,
            timestamp   DATETIME DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (incident_id) REFERENCES incidents(id)
        )""")
        conn.execute("""
            INSERT INTO dispatch_events (id, incident_id, unit_id, event_type, message, timestamp)
            SELECT id, incident_id, unit_id, event_type, message, timestamp
            FROM dispatch_events_v1
        """)
        conn.execute("DROP TABLE dispatch_events_v1")
        conn.commit()
        print("[DB] Migration B: dispatch_events table updated (OVERRIDE_PAUSE, OVERRIDE_RESUME)")
>>>>>>> origin/main


def init_db():
    """Create all tables if they don't exist yet."""
    conn = get_connection()
    cur = conn.cursor()

    cur.executescript("""
    -- ── 1. AGENCIES ──────────────────────────────────────────────────────────
    CREATE TABLE IF NOT EXISTS agencies (
        id              INTEGER PRIMARY KEY AUTOINCREMENT,
        name            TEXT    NOT NULL,
        category        TEXT    NOT NULL CHECK(category IN
                            ('Fire','KSEB','Police','DHS','Admin',
                             'PWD','Forest','Cooperation','DMO','KWA','NDRF','Navy','Army')),
        esf_role        TEXT,
        whatsapp        TEXT,
        latitude        REAL,
        longitude       REAL,
        region          TEXT DEFAULT 'TVM'
    );

    -- ── 2. RESOURCES (Hospitals & Relief Shelters) ───────────────────────────
    CREATE TABLE IF NOT EXISTS resources (
        id              INTEGER PRIMARY KEY AUTOINCREMENT,
        name            TEXT    NOT NULL,
        type            TEXT    NOT NULL CHECK(type IN ('Hospital','Shelter','Fire')),
        cap_total       INTEGER DEFAULT 0,
        cap_avail       INTEGER DEFAULT 0,
        er_total        INTEGER DEFAULT 0,
        er_avail        INTEGER DEFAULT 0,
        lat             REAL,
        lon             REAL,
        inclusive       INTEGER DEFAULT 0,
        shelter_type    TEXT DEFAULT 'General' CHECK(shelter_type IN
                            ('General','Male','Female_Children','Disability','LGBTQIA+')),
        status          TEXT DEFAULT 'Active' CHECK(status IN ('Active','Full','Cut-off'))
    );

    -- ── 3. RESCUE UNITS (Synthetic Fleet) ───────────────────────────────────
    CREATE TABLE IF NOT EXISTS rescue_units (
        id                  INTEGER PRIMARY KEY AUTOINCREMENT,
        name                TEXT    NOT NULL,
        unit_type           TEXT    NOT NULL CHECK(unit_type IN
                                ('Fire_Rescue','Fishermen','NDRF','IAF_Navy','Army')),
        boat_type           TEXT    CHECK(boat_type IN
                                ('IRB','Dinghy','Fishermen_Boat','OBM_Boat',
                                 'Helicopter_Light','Helicopter_Medium','Engineering_Column')),
        crew_size           INTEGER DEFAULT 1,
        victim_capacity     INTEGER DEFAULT 1,
        status              TEXT DEFAULT 'Available' CHECK(status IN
                                ('Available','Deployed','Returning','Standby')),
        current_incident_id INTEGER,
        base_lat            REAL,
        base_lon            REAL,
        sorties_completed   INTEGER DEFAULT 0,
        FOREIGN KEY (current_incident_id) REFERENCES incidents(id)
    );

    -- ── 4. INCIDENTS (SOS Triage) — v2.0 schema ────────────────────────────
    CREATE TABLE IF NOT EXISTS incidents (
        id              INTEGER PRIMARY KEY AUTOINCREMENT,
        -- Contact
        phone           TEXT    NOT NULL,
        victim_name     TEXT,
        aadhar_id       TEXT,
        -- Demographics
        male_cnt        INTEGER DEFAULT 0,
        female_cnt      INTEGER DEFAULT 0,
        child_cnt       INTEGER DEFAULT 0,
        total_victims   INTEGER DEFAULT 0,
        -- Priority
        severity        TEXT    CHECK(severity IN ('Critical','High','Medium','Low')),
        priority        TEXT    DEFAULT 'Standard' CHECK(priority IN ('Standard','ULTRA_PRIORITY')),
        -- Needs
        medical_cnt     INTEGER DEFAULT 0,
        shelter_cnt     INTEGER DEFAULT 0,
        is_lgbtq        INTEGER DEFAULT 0,
        is_disability   INTEGER DEFAULT 0,
        -- Hazards
        fire_hzd        INTEGER DEFAULT 0,
        power_hzd       INTEGER DEFAULT 0,
        emergency_type  TEXT    CHECK(emergency_type IN
                            ('Fire','Electrical','Sewage','Flood','Road','Tree','Other')),
        flood_level     INTEGER DEFAULT 0 CHECK(flood_level BETWEEN 0 AND 5),
        -- Security
        vip_flagged     INTEGER DEFAULT 0,
        extra_comments  TEXT,
        -- Location
        lat             REAL,
        lon             REAL,
        -- Status
        timestamp       DATETIME DEFAULT CURRENT_TIMESTAMP,
        status          TEXT DEFAULT 'Pending'
                            CHECK(status IN ('Pending','Triage_Complete',
<<<<<<< HEAD
                                             'Dispatched','Rescue_Complete', 'PAUSED_BY_OVERRIDE', 'In_Transit', 'Resolved')),
        displaced_by_id INTEGER DEFAULT NULL,
        paused_by_override INTEGER DEFAULT 0,
        assigned_resource_id INTEGER DEFAULT NULL
=======
                                             'Dispatched','Rescue_Complete','Resolved',
                                             'PAUSED_BY_OVERRIDE')),
        paused_by_incident_id INTEGER
>>>>>>> origin/main
    );

    -- ── 5. VICTIMS (Individual Tracking) ────────────────────────────────────
    CREATE TABLE IF NOT EXISTS victims (
        id                  INTEGER PRIMARY KEY AUTOINCREMENT,
        incident_id         INTEGER NOT NULL,
        name                TEXT,
        phone               TEXT,
        aadhar_id           TEXT,
        gender              TEXT    CHECK(gender IN ('Male','Female','Child')),
        needs_medical       INTEGER DEFAULT 0,
        is_lgbtq            INTEGER DEFAULT 0,
        is_disability       INTEGER DEFAULT 0,
        severity            TEXT    DEFAULT 'Low' CHECK(severity IN ('Critical','High','Medium','Low')),
        status              TEXT    DEFAULT 'Reported' CHECK(status IN
                                ('Reported','Evacuated','In_Transit','Admitted','Sheltered','Deferred')),
        assigned_resource_id INTEGER,
        admission_time      DATETIME,
        placed_at           TEXT,
        rescue_unit         TEXT,
        FOREIGN KEY (incident_id) REFERENCES incidents(id),
        FOREIGN KEY (assigned_resource_id) REFERENCES resources(id)
    );

    -- ── 6. RESCUE UNIT ASSIGNMENTS ───────────────────────────────────────────
    CREATE TABLE IF NOT EXISTS rescue_unit_assignments (
        id                  INTEGER PRIMARY KEY AUTOINCREMENT,
        incident_id         INTEGER NOT NULL,
        unit_id             INTEGER NOT NULL,
        assigned_at         DATETIME DEFAULT CURRENT_TIMESTAMP,
        dispatched_at       DATETIME,
        rescue_completed_at DATETIME,
        returned_at         DATETIME,
        victims_rescued     INTEGER DEFAULT 0,
        eta_minutes         REAL,
        distance_km         REAL,
        status              TEXT DEFAULT 'Assigned' CHECK(status IN
                                ('Assigned','Dispatched','Rescue_Complete','Returned')),
        rescue_unit_name    TEXT,
        FOREIGN KEY (incident_id) REFERENCES incidents(id),
        FOREIGN KEY (unit_id) REFERENCES rescue_units(id)
    );

    -- ── 7. DISPATCH EVENTS (Incident Timeline) ──────────────────────────────
    CREATE TABLE IF NOT EXISTS dispatch_events (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        incident_id INTEGER NOT NULL,
        unit_id     INTEGER,
        event_type  TEXT    CHECK(event_type IN
                        ('UNIT_ASSIGNED','DISPATCHED','RESCUE_COMPLETE',
                         'VICTIM_PLACED','UNIT_RETURNED','FRAUD_ALERT',
                         'VIP_BLOCKED','ULTRA_PRIORITY','TRIAGE_COMPLETE','OVERRIDE',
                         'ADMISSION_START','ADMISSION_COMPLETE','SHELTER_FALLBACK',
<<<<<<< HEAD
                         'PAUSED_BY_OVERRIDE','RESUMED_FROM_OVERRIDE')),
=======
                         'OVERRIDE_PAUSE','OVERRIDE_RESUME')),
>>>>>>> origin/main
        message     TEXT    NOT NULL,
        timestamp   DATETIME DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (incident_id) REFERENCES incidents(id)
    );

    -- ── 8. AUDIT LOG (Thought Trace / Transparency Ledger) ──────────────────
    CREATE TABLE IF NOT EXISTS audit_logs (
        id              INTEGER PRIMARY KEY AUTOINCREMENT,
        incident_id     INTEGER,
        aadhar_id       TEXT,
        agent           TEXT,
        decision        TEXT    CHECK(decision IN ('APPROVED','REJECTED','REDIRECTED','VIP_BLOCKED','FRAUD_ALERT','OVERRIDE','CONSENSUS')),
        reasoning       TEXT,
        citation        TEXT,
        fleet_check     TEXT,
        consensus_score REAL,
        timestamp       DATETIME DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (incident_id) REFERENCES incidents(id)
    );

    -- ── 9. ALLOCATIONS (Dispatch Records — kept for backward compat) ─────────
    CREATE TABLE IF NOT EXISTS allocations (
        id              INTEGER PRIMARY KEY AUTOINCREMENT,
        incident_id     INTEGER,
        resource_id     INTEGER,
        agency_ids      TEXT,
        eta_minutes     REAL,
        distance_km     REAL,
        assignment_time DATETIME DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (incident_id) REFERENCES incidents(id),
        FOREIGN KEY (resource_id) REFERENCES resources(id)
    );

    -- ── 10. FRAUD DATABASE ───────────────────────────────────────────────────
    CREATE TABLE IF NOT EXISTS fraud_db (
        aadhar_id   TEXT PRIMARY KEY,
        reason      TEXT,
        flagged_at  DATETIME DEFAULT CURRENT_TIMESTAMP
    );
    """)

    # Apply migrations for existing databases (idempotent)
    _apply_schema_migrations(conn)

    conn.commit()

    # Apply v2.1 migrations for existing databases
    _apply_schema_migrations(conn)

    conn.close()
    print("[DB] v2.1 Schema initialised at", DB_PATH)


if __name__ == "__main__":
    init_db()