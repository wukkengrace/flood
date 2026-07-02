"""
database.py — SQLite schema for Sentinel-AI v2.1
Thiruvananthapuram (TVM) focused.

Override state-machine (reconciled):
  - incidents.status gains 'PAUSED_BY_OVERRIDE'
  - incidents.paused_by_incident_id  → which incident displaced this one
  - incidents.assigned_resource_id   → resource intended for admission (survives preemption)
  - dispatch_events gains 'OVERRIDE_PAUSE' / 'OVERRIDE_RESUME' event types
"""

import sqlite3
import os
from contextlib import contextmanager

DB_PATH = os.path.join(os.path.dirname(__file__), "sentinel.db")


def get_connection():
    """Return a SQLite connection with row_factory for dict-like access."""
    conn = sqlite3.connect(DB_PATH, check_same_thread=False, timeout=15.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    # Wait up to 15s for a write lock instead of raising "database is locked"
    # immediately — many short-lived daemon threads contend on the single writer.
    conn.execute("PRAGMA busy_timeout=15000")
    return conn


@contextmanager
def db_tx():
    """
    Transactional connection helper. Commits on success, rolls back on error,
    and ALWAYS closes — no leaked connections on error paths.

        with db_tx() as conn:
            conn.execute(...)
    """
    conn = get_connection()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def claim_beds(resource_id: int, n: int) -> int:
    """
    Atomically claim up to `n` beds at a resource. Returns the number actually
    claimed (n on success, fewer if capacity was short, 0 if none left).

    The decrement and the capacity guard happen in a single UPDATE, so two
    concurrent admissions can never over-allocate past available capacity
    (fixes the read-then-write TOCTOU between nearest_resource and admission).
    """
    if n <= 0:
        return 0
    with db_tx() as conn:
        # Fast path: claim the full amount atomically iff capacity allows.
        cur = conn.execute(
            "UPDATE resources SET cap_avail = cap_avail - ? WHERE id = ? AND cap_avail >= ?",
            (n, resource_id, n),
        )
        if cur.rowcount == 1:
            claimed = n
        else:
            # Shortfall path: claim the remainder one GUARDED decrement at a
            # time. Each UPDATE re-checks cap_avail >= 1 atomically, so two
            # concurrent shortfall claimers can never drive capacity negative
            # (fixes the read-then-write TOCTOU of the old SELECT + blind
            # decrement, where both could read avail=1 and both subtract it).
            claimed = 0
            for _ in range(n):
                got = conn.execute(
                    "UPDATE resources SET cap_avail = cap_avail - 1 "
                    "WHERE id = ? AND cap_avail >= 1",
                    (resource_id,),
                ).rowcount
                if got != 1:
                    break
                claimed += 1
        # Mark Full when exhausted.
        conn.execute(
            "UPDATE resources SET status='Full' WHERE id = ? AND cap_avail <= 0",
            (resource_id,),
        )
        return claimed


def claim_er_slots(resource_id: int, n: int) -> int:
    """Atomically claim up to `n` ER slots for critical medical admissions."""
    if n <= 0:
        return 0
    with db_tx() as conn:
        claimed = 0
        for _ in range(n):
            got = conn.execute(
                "UPDATE resources SET er_avail = er_avail - 1 "
                "WHERE id = ? AND er_avail >= 1",
                (resource_id,),
            ).rowcount
            if got != 1:
                break
            claimed += 1
        return claimed


def release_capacity(resource_id: int, beds: int = 0, er_slots: int = 0) -> tuple[int, int]:
    """Release up to `beds` general beds and `er_slots` ER slots without exceeding totals."""
    if beds <= 0 and er_slots <= 0:
        return (0, 0)
    with db_tx() as conn:
        row = conn.execute(
            "SELECT cap_total, cap_avail, er_total, er_avail FROM resources WHERE id=?",
            (resource_id,),
        ).fetchone()
        if not row:
            return (0, 0)

        bed_release = max(0, min(beds, row["cap_total"] - row["cap_avail"]))
        er_release = max(0, min(er_slots, row["er_total"] - row["er_avail"]))
        if bed_release or er_release:
            conn.execute(
                """UPDATE resources
                   SET cap_avail = cap_avail + ?,
                       er_avail = er_avail + ?,
                       status = CASE WHEN status='Full' THEN 'Active' ELSE status END
                   WHERE id=?""",
                (bed_release, er_release, resource_id),
            )
        return (bed_release, er_release)


# ══════════════════════════════════════════════════════════════════════════════
# SCHEMA MIGRATIONS — idempotent, safe on fresh and existing databases
# ══════════════════════════════════════════════════════════════════════════════

def _apply_schema_migrations(conn):
    """
    Apply v2.1 schema migrations for existing databases. Idempotent.
    On a fresh database (created by init_db's executescript) every branch is a
    no-op because the canonical schema already contains the target columns.
    """

    def _has_column(table, column):
        cols = conn.execute(f"PRAGMA table_info({table})").fetchall()
        return any(c[1] == column for c in cols)

    def _has_table(table):
        return conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
        ).fetchone() is not None

    conn.execute("PRAGMA foreign_keys=OFF")

    # ── Migration A: incidents — status CHECK + override columns ───────────────
    if _has_table('incidents'):
        row = conn.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name='incidents'"
        ).fetchone()
        needs_rebuild = row and 'PAUSED_BY_OVERRIDE' not in row[0]

        if needs_rebuild:
            conn.execute("ALTER TABLE incidents RENAME TO incidents_v1")
            conn.execute(_INCIDENTS_DDL)
            src_cols = [c[1] for c in conn.execute("PRAGMA table_info(incidents_v1)").fetchall()]
            tgt_cols = [c[1] for c in conn.execute("PRAGMA table_info(incidents)").fetchall()]
            common = [c for c in src_cols if c in tgt_cols]
            cols_str = ', '.join(common)
            conn.execute(f"INSERT INTO incidents ({cols_str}) SELECT {cols_str} FROM incidents_v1")
            conn.execute("DROP TABLE incidents_v1")
            print("[Migration] incidents rebuilt (PAUSED_BY_OVERRIDE status + override columns)")
        else:
            # Table CHECK is fine — just add any missing override columns.
            for col, defn in [
                ("paused_by_incident_id", "INTEGER"),
                ("assigned_resource_id", "INTEGER DEFAULT NULL"),
            ]:
                if not _has_column('incidents', col):
                    try:
                        conn.execute(f"ALTER TABLE incidents ADD COLUMN {col} {defn}")
                    except Exception:
                        pass

    # ── Migration B: victims — admission columns + 'Deferred' status ───────────
    if _has_table('victims'):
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

    # ── Migration C: rescue_unit_assignments.rescue_unit_name ──────────────────
    if _has_table('rescue_unit_assignments') and not _has_column('rescue_unit_assignments', 'rescue_unit_name'):
        try:
            conn.execute("ALTER TABLE rescue_unit_assignments ADD COLUMN rescue_unit_name TEXT")
        except Exception:
            pass

    # ── Migration D: dispatch_events — OVERRIDE_PAUSE / OVERRIDE_RESUME types ───
    if _has_table('dispatch_events'):
        row = conn.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name='dispatch_events'"
        ).fetchone()
        if row and 'OVERRIDE_PAUSE' not in row[0]:
            conn.execute("ALTER TABLE dispatch_events RENAME TO dispatch_events_v1")
            conn.execute(_DISPATCH_EVENTS_DDL)
            conn.execute("""
                INSERT INTO dispatch_events (id, incident_id, unit_id, event_type, message, timestamp)
                SELECT id, incident_id, unit_id, event_type, message, timestamp
                FROM dispatch_events_v1
            """)
            conn.execute("DROP TABLE dispatch_events_v1")
            print("[Migration] dispatch_events rebuilt (OVERRIDE_PAUSE, OVERRIDE_RESUME)")

    conn.execute("PRAGMA foreign_keys=ON")


# ── Canonical DDL (shared by init_db + migrations so they never drift) ─────────

_INCIDENTS_DDL = """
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
                                         'Dispatched','Rescue_Complete','Resolved',
                                         'PAUSED_BY_OVERRIDE')),
    -- Override state machine
    paused_by_incident_id INTEGER,
    assigned_resource_id  INTEGER DEFAULT NULL
)
"""

_DISPATCH_EVENTS_DDL = """
CREATE TABLE IF NOT EXISTS dispatch_events (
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
)
"""


def init_db():
    """Create all tables if they don't exist yet."""
    conn = get_connection()
    cur = conn.cursor()

    cur.executescript(f"""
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

    -- ── 4. INCIDENTS (SOS Triage) — v2.1 schema ────────────────────────────
    {_INCIDENTS_DDL};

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
    {_DISPATCH_EVENTS_DDL};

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

    # Apply migrations for existing databases (idempotent — no-op on fresh DB)
    _apply_schema_migrations(conn)

    conn.commit()
    conn.close()
    print("[DB] v2.1 Schema initialised at", DB_PATH)


if __name__ == "__main__":
    init_db()
