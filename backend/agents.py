"""
agents.py — Sentinel-AI v2.0 Multi-Agent Crew (CrewAI + Ollama)
────────────────────────────────────────────────────────────────
4 dedicated models, one per agent role:
  Comm Director   → Llama-3.2-1B-Instruct-Abliterated (uncensored, ultra-lightweight)
  Strategy Lead   → deepseek-r1:8b                    (reasoning model, legal audit)
  Local Liaison   → dolphin3:8b                        (uncensored, JSON/tool-calling)
  Operations      → Llama-3.2-3B-Instruct-Abliterated (uncensored, ETA math + dispatch)

v2.0 Changes:
  - 10-minute admission simulation (configurable via ADMISSION_DELAY_SECONDS)
  - Fleet-specific override gate (only activates when specific fleet is 100% occupied)
  - External shelter fallback (search beyond local zone when capacity = 0)
  - Multi-agent consensus scoring (20% weight)
  - DM Act 2005 Sections 30 & 34 citations in audit trail
  - Aadhaar ID logged in audit entries
  - Sewage → Fishermen dispatch default

DB writes and resource allocation happen in Python wrappers, not LLM tool-calls.
"""

import os
import json
import sqlite3
import datetime
import math
import asyncio
import threading
import time
from typing import Any, Dict, List

from crewai import Agent, Task, Crew, Process
from crewai import LLM

from database import get_connection
from haversine import nearest_resource, rank_resources
from ingest_kb import query_kb
from priority_engine import engine as priority_engine, DM_ACT_CITATIONS

# ── Configurable Admission Delay ──────────────────────────────────────────────
ADMISSION_DELAY_SECONDS = int(os.getenv("ADMISSION_DELAY_SECONDS", "300"))
ADMISSION_EVENTS = {}  # Dict[int, threading.Event]
_ADMISSION_LOCK = threading.Lock()  # Thread-safe access to ADMISSION_EVENTS

# ── Admission Cancellation Registry (for override preemption) ─────────────────
_ADMISSION_CANCEL_EVENTS: Dict[int, threading.Event] = {}
_ADMISSION_LOCK = threading.Lock()


# ── LLM Factories ─────────────────────────────────────────────────────────────

def _llm_comm():
    """Comm Director — Abliterated Llama 3.2 1B (uncensored, ultra-lightweight)."""
    return LLM(model="ollama/huihui_ai/llama3.2-abliterate:1b",  base_url="http://localhost:11434", temperature=0.1, timeout=300)

def _llm_strategy():
    """Strategy Lead — deepseek-r1:8b (reasoning chain)."""
    return LLM(model="ollama/deepseek-r1:8b", base_url="http://localhost:11434", temperature=0.05, timeout=900)

def _llm_liaison():
    """Local Liaison — Dolphin 3 8B (uncensored, instruction following, JSON)."""
    return LLM(model="ollama/dolphin3:8b",  base_url="http://localhost:11434", temperature=0.1, timeout=900)

def _llm_ops():
    """Operations — Abliterated Llama 3.2 3B (uncensored, efficient generalist)."""
    return LLM(model="ollama/huihui_ai/llama3.2-abliterate:3b",  base_url="http://localhost:11434", temperature=0.1, timeout=900)


# ── Python-Side DB Helpers ────────────────────────────────────────────────────

def _fetch_resources() -> list:
    conn = get_connection()
    rows = conn.execute("SELECT * FROM resources WHERE status='Active'").fetchall()
    conn.close()
    return [dict(r) for r in rows]


def _write_audit(incident_id: int, agent: str, decision: str, reasoning: str,
                 citation: str = "", aadhar_id: str = None, fleet_check: str = None,
                 consensus_score: float = None):
    conn = get_connection()
    conn.execute(
        """INSERT INTO audit_logs (incident_id, aadhar_id, agent, decision, reasoning,
                                   citation, fleet_check, consensus_score)
           VALUES (?,?,?,?,?,?,?,?)""",
        (incident_id, aadhar_id, agent, decision, reasoning, citation, fleet_check, consensus_score)
    )
    conn.commit()
    conn.close()


def _log_dispatch_event(incident_id: int, event_type: str, message: str, unit_id: int = None):
    conn = get_connection()
    conn.execute(
        "INSERT INTO dispatch_events (incident_id, unit_id, event_type, message) VALUES (?,?,?,?)",
        (incident_id, unit_id, event_type, message)
    )
    conn.commit()
    conn.close()


def _get_available_unit(unit_type: str, incident_lat: float, incident_lon: float) -> dict | None:
    """Return the nearest available rescue unit of the required type."""
    conn = get_connection()
    rows = conn.execute(
        "SELECT * FROM rescue_units WHERE unit_type=? AND status='Available'", (unit_type,)
    ).fetchall()
    conn.close()
    units = [dict(r) for r in rows]
    if not units:
        return None
    def dist(u):
        dlat = math.radians(u["base_lat"] - incident_lat)
        dlon = math.radians(u["base_lon"] - incident_lon)
        a = math.sin(dlat/2)**2 + math.cos(math.radians(incident_lat)) * math.cos(math.radians(u["base_lat"])) * math.sin(dlon/2)**2
        return 6371 * 2 * math.asin(math.sqrt(a))
    units.sort(key=dist)
    best = units[0]
    best["distance_km"] = dist(best)
    return best


def _get_deployed_unit(unit_type: str, incident_lat: float, incident_lon: float) -> dict | None:
    """
    Return the LOWEST-PRIORITY deployed unit for override reassignment.

    Selection logic (no progress consideration):
    1. Filter to units of required type that are Deployed
    2. Score the incident each unit is currently serving
    3. Pick the unit serving the LOWEST priority score mission
    4. Tie-break by distance (nearest wins)
    """
    from priority_engine import engine as _pe

    conn = get_connection()
    rows = conn.execute("""
        SELECT ru.*, i.id as inc_id, i.severity, i.emergency_type, i.flood_level,
               i.medical_cnt, i.is_disability, i.is_lgbtq
        FROM rescue_units ru
        JOIN incidents i ON ru.current_incident_id = i.id
        WHERE ru.unit_type=? AND ru.status='Deployed'
    """, (unit_type,)).fetchall()
    conn.close()

    units = [dict(r) for r in rows]
    if not units:
        return None

    candidates = []
    for u in units:
        # Score the incident this unit is serving
        inc_dict = {
            "severity": u.get("severity", "Low"),
            "emergency_type": u.get("emergency_type", "Other"),
            "flood_level": u.get("flood_level", 0),
            "medical_cnt": u.get("medical_cnt", 0),
            "is_disability": u.get("is_disability", 0),
            "is_lgbtq": u.get("is_lgbtq", 0),
        }
        score, raw_score = _pe.score_incident(inc_dict)

        # Calculate distance for tie-breaking
        dlat = math.radians(u["base_lat"] - incident_lat)
        dlon = math.radians(u["base_lon"] - incident_lon)
        a = math.sin(dlat/2)**2 + math.cos(math.radians(incident_lat)) * math.cos(math.radians(u["base_lat"])) * math.sin(dlon/2)**2
        dist_km = 6371 * 2 * math.asin(math.sqrt(a))

        candidates.append({
            **u,
            "active_score": score,
            "active_raw_score": raw_score,
            "distance_km": dist_km,
        })

    if not candidates:
        return None

    # Sort by: lowest priority score first, then nearest distance (tie-break)
    candidates.sort(key=lambda c: (c["active_score"], c["distance_km"]))
    best = candidates[0]
    return best


def _get_fleet_status() -> dict:
    """Get availability counts for each fleet type (for fleet-specific gate check)."""
    conn = get_connection()
    rows = conn.execute("""
        SELECT unit_type,
               COUNT(*) as total,
               SUM(CASE WHEN status='Available' THEN 1 ELSE 0 END) as available
        FROM rescue_units GROUP BY unit_type
    """).fetchall()
    conn.close()
    return {dict(r)["unit_type"]: {"total": dict(r)["total"], "available": dict(r)["available"]} for r in rows}


def _get_active_mission_contexts(unit_type: str) -> list:
    """
    Return score context dicts for currently dispatched missions served by
    the SPECIFIC fleet type (unit_type).  Only incidents assigned to units
    of the requested type are included — this ensures the aggregate residual
    cost comparison is fleet-scoped, not system-wide.
    """
    conn = get_connection()
    rows = conn.execute("""
        SELECT i.*,
               a.distance_km
        FROM incidents i
        JOIN rescue_unit_assignments a ON a.incident_id = i.id
        JOIN rescue_units ru ON ru.id = a.unit_id
        WHERE i.status IN ('Dispatched', 'Rescue_Complete')
          AND a.status IN ('Dispatched', 'Rescue_Complete')
          AND ru.unit_type = ?
    """, (unit_type,)).fetchall()
    conn.close()

    missions = []
    for r in [dict(row) for row in rows]:
        score, raw_score = priority_engine.score_incident(r)
        missions.append({
            "score":      score,
            "raw_score":  raw_score,
            "distance_m": (r.get("distance_km") or 5.0) * 1000,
        })
    return missions


def _assign_rescue_unit(incident_id: int, unit: dict, eta_min: float) -> int:
    """Assign unit to incident, return assignment ID."""
    conn = get_connection()
    conn.execute(
        "UPDATE rescue_units SET status='Deployed', current_incident_id=? WHERE id=?",
        (incident_id, unit["id"])
    )
    conn.execute(
        "UPDATE incidents SET status='Dispatched' WHERE id=?", (incident_id,)
    )
    unit_name = unit.get("name", "Unknown")
    cur = conn.execute(
        """INSERT INTO rescue_unit_assignments
           (incident_id, unit_id, dispatched_at, eta_minutes, distance_km, status, rescue_unit_name)
           VALUES (?,?,CURRENT_TIMESTAMP,?,?,'Dispatched',?)""",
        (incident_id, unit["id"], eta_min, unit["distance_km"], unit_name)
    )
    assignment_id = cur.lastrowid
    # Set rescue_unit name on all victims for this incident
    conn.execute(
        "UPDATE victims SET rescue_unit=? WHERE incident_id=?",
        (unit_name, incident_id)
    )
    conn.commit()
    conn.close()
    return assignment_id


def _place_victims_in_transit(incident_id: int):
    """Mark all victims of an incident as In_Transit (before admission simulation)."""
    conn = get_connection()
    conn.execute(
        "UPDATE victims SET status='In_Transit' WHERE incident_id=? AND status='Reported'",
        (incident_id,)
    )
    conn.commit()
    conn.close()


def _complete_admission(incident_id: int, resource_id: int, push_sse):
    """
    Simulate hospital/shelter check-in with configurable delay.
    Resource capacity is ONLY decremented AFTER the delay completes.
    """
    # Guard: if override happened before admission even started, exit immediately
    conn = get_connection()
    status_row = conn.execute("SELECT status FROM incidents WHERE id=?", (incident_id,)).fetchone()
    conn.close()
    if status_row and dict(status_row)["status"] == "PAUSED_BY_OVERRIDE":
        return  # Pre-empted before admission started; resumption handled by _restart_admission_for_paused

    _log_dispatch_event(incident_id, "ADMISSION_START",
                        f"Admission simulation started ({ADMISSION_DELAY_SECONDS}s delay). Victims In-Transit.")
    push_sse(f"[Admission] 🏥 Check-in simulation started — {ADMISSION_DELAY_SECONDS}s delay...")

<<<<<<< HEAD
    # The 10-minute mock sleep (configurable) — now interruptible
    with _ADMISSION_LOCK:
        if incident_id not in ADMISSION_EVENTS:
            ADMISSION_EVENTS[incident_id] = threading.Event()
        event = ADMISSION_EVENTS[incident_id]

    interrupted = event.wait(timeout=ADMISSION_DELAY_SECONDS)

    with _ADMISSION_LOCK:
        ADMISSION_EVENTS.pop(incident_id, None)

    if interrupted:
        _log_dispatch_event(incident_id, "PAUSED_BY_OVERRIDE",
                            "Admission simulation interrupted by higher-priority override.")
        push_sse(f"[OVERRIDE_PAUSE] 🛑 Incident #{incident_id} admission interrupted. Awaiting fleet availability.")
        return False
=======
    # Cancellable sleep: threading.Event.wait returns True if cancelled, False if timed out normally
    cancel_event = threading.Event()
    with _ADMISSION_LOCK:
        _ADMISSION_CANCEL_EVENTS[incident_id] = cancel_event

    cancelled = cancel_event.wait(timeout=ADMISSION_DELAY_SECONDS)

    with _ADMISSION_LOCK:
        _ADMISSION_CANCEL_EVENTS.pop(incident_id, None)

    if cancelled:
        push_sse(f"[Admission Paused] ⏸ Incident #{incident_id} admission preempted by override. Timer deleted.")
        _log_dispatch_event(incident_id, "OVERRIDE_PAUSE",
                            f"Admission timer cancelled for incident #{incident_id} — preempted by higher-priority override. Will reset to {ADMISSION_DELAY_SECONDS}s on resume.")
        return  # early exit — do NOT commit victims or decrement capacity
>>>>>>> origin/main

    conn = get_connection()
    if resource_id:
        # Look up resource name for placed_at column
        resource_row = conn.execute("SELECT name FROM resources WHERE id=?", (resource_id,)).fetchone()
        resource_name = resource_row["name"] if resource_row else None

        # Medical victims → Admitted at Hospital
        conn.execute(
            """UPDATE victims SET status='Admitted', assigned_resource_id=?,
               admission_time=CURRENT_TIMESTAMP, placed_at=?
               WHERE incident_id=? AND needs_medical=1 AND status='In_Transit'""",
            (resource_id, resource_name, incident_id)
        )
        # Non-medical victims → Sheltered
        conn.execute(
            """UPDATE victims SET status='Sheltered', assigned_resource_id=?,
               admission_time=CURRENT_TIMESTAMP, placed_at=?
               WHERE incident_id=? AND needs_medical=0 AND status='In_Transit'""",
            (resource_id, resource_name, incident_id)
        )
        # NOW decrement resource capacity (only after admission complete)
        victim_count = conn.execute(
            "SELECT COUNT(*) FROM victims WHERE incident_id=? AND assigned_resource_id=?",
            (incident_id, resource_id)
        ).fetchone()[0]
        conn.execute(
            "UPDATE resources SET cap_avail = MAX(0, cap_avail - ?) WHERE id=?",
            (victim_count, resource_id)
        )
        # Check if resource is now full
        resource = conn.execute("SELECT cap_avail FROM resources WHERE id=?", (resource_id,)).fetchone()
        if resource and dict(resource)["cap_avail"] <= 0:
            conn.execute("UPDATE resources SET status='Full' WHERE id=?", (resource_id,))

        # Fix: Update victims_rescued counter in rescue_unit_assignments
        total_rescued = conn.execute(
            "SELECT COUNT(*) FROM victims WHERE incident_id=?", (incident_id,)
        ).fetchone()[0]
        conn.execute(
            "UPDATE rescue_unit_assignments SET victims_rescued=? WHERE incident_id=? AND status IN ('Dispatched','Rescue_Complete')",
            (total_rescued, incident_id)
        )
    conn.commit()
    conn.close()

    _log_dispatch_event(incident_id, "ADMISSION_COMPLETE",
                        f"Admission complete. Resource #{resource_id} capacity decremented.")
    push_sse(f"[Admission Complete] ✅ Victims admitted — resource capacity updated.")

    return True


def _schedule_rescue_complete(assignment_id: int, unit_id: int, incident_id: int,
                               eta_min: float, resource_id: int, push_sse):
    """
    v2.0: Auto-simulate rescue complete after ETA, then run 10-minute admission.
    Fleet unit returns to Available INSTANTLY after victim pickup (unless interrupted).
    Resource capacity decrements ONLY after admission delay.
    """
    # Persist the resource intention to DB so it survives preemptions
    conn_r = get_connection()
    conn_r.execute("UPDATE incidents SET assigned_resource_id=? WHERE id=?", (resource_id, incident_id))
    conn_r.commit()
    conn_r.close()

    def _complete():
        # Fast simulation wait for rescue pickup
        time.sleep(2)

        # ── Step 1: Rescue complete — pick up victims ─────────────────────
        conn = get_connection()
        conn.execute(
            """UPDATE rescue_unit_assignments
               SET status='Rescue_Complete', rescue_completed_at=CURRENT_TIMESTAMP
               WHERE id=?""",
            (assignment_id,)
        )
        # Conditional update: don't overwrite PAUSED_BY_OVERRIDE if override happened
        # during the 2s rescue simulation window
        conn.execute(
            "UPDATE incidents SET status='Rescue_Complete' WHERE id=? AND status='Dispatched'",
            (incident_id,)
        )
        # Check if incident was paused by override while we were simulating rescue
        paused_check = conn.execute(
            "SELECT status FROM incidents WHERE id=?", (incident_id,)
        ).fetchone()
        was_paused_during_rescue = (
            dict(paused_check)["status"] == "PAUSED_BY_OVERRIDE" if paused_check else False
        )
        conn.commit()
        conn.close()

        if was_paused_during_rescue:
            # Thread exits — resumption handled by _restart_admission_for_paused
            push_sse(f"[Override] Incident #{incident_id} was paused during rescue simulation — thread exiting.")
            return

        # Set victims to In-Transit
        _place_victims_in_transit(incident_id)

        _log_dispatch_event(incident_id, "RESCUE_COMPLETE",
                            f"Rescue unit #{unit_id} confirmed victim pickup.", unit_id)
        push_sse(f"[Rescue Complete] Unit #{unit_id} confirmed pickup — victims now In-Transit.")

        # ── Step 2: Start admission simulation (10-minute delay) ──────────
        # Fleet unit stays with victims (Deployed) until admission completes
        completed = _complete_admission(incident_id, resource_id, push_sse)
        
        if not completed:
            # Sleep was interrupted by override event. Abandon thread cleanly.
            return

        # ── Step 3: Fleet unit returns as the incident resolves ──────────
        time.sleep(1)
        conn = get_connection()
        conn.execute(
            """UPDATE rescue_unit_assignments SET status='Returned', returned_at=CURRENT_TIMESTAMP WHERE id=?""",
            (assignment_id,)
        )
        conn.execute(
            """UPDATE rescue_units SET status='Available', current_incident_id=NULL,
               sorties_completed=sorties_completed+1 WHERE id=?""",
            (unit_id,)
        )
<<<<<<< HEAD
        
        # Mark incident as resolved after admission
        conn.execute(
            "UPDATE incidents SET status='Resolved' WHERE id=?", (incident_id,)
        )
        conn.commit()
=======
        conn.commit()
        conn.close()
        _log_dispatch_event(incident_id, "UNIT_RETURNED",
                            f"Unit #{unit_id} returned to base — Available for next mission.", unit_id)
        push_sse(f"[Unit Returned] Unit #{unit_id} back at base — Available for next mission.")

        # ── Step 3: Start admission simulation (10-minute delay) ──────────
        _complete_admission(incident_id, resource_id, push_sse)

        # Only mark Resolved + trigger resumptions if admission was NOT cancelled by override.
        # If it was cancelled, _pause_incident_by_override already set status=PAUSED_BY_OVERRIDE
        # on the *paused* incident; this incident itself stays at Rescue_Complete until here.
        conn = get_connection()
        inc_row = conn.execute(
            "SELECT status FROM incidents WHERE id=?", (incident_id,)
        ).fetchone()
        current_status = dict(inc_row)["status"] if inc_row else None
>>>>>>> origin/main
        conn.close()
        
        _log_dispatch_event(incident_id, "UNIT_RETURNED",
                            f"Unit #{unit_id} returned to base — Available for next mission.", unit_id)
        push_sse(f"[Unit Returned] Unit #{unit_id} back at base — Available for next mission.")

        # ── Step 4: Auto-Resume displaced missions ──────────
        _resume_paused_incidents(incident_id, push_sse)

        # ── Step 5: Priority queue — dispatch highest-priority pending incident
        _dispatch_pending_by_priority(unit_id, push_sse)

        if current_status == "Rescue_Complete":
            conn = get_connection()
            conn.execute(
                "UPDATE incidents SET status='Resolved' WHERE id=?", (incident_id,)
            )
            conn.commit()
            conn.close()
            # Resume any incidents that were paused because this incident took their unit
            _resume_paused_incidents(incident_id, push_sse)

    t = threading.Thread(target=_complete, daemon=True)
    t.start()


<<<<<<< HEAD
def _resume_paused_incidents(resolved_incident_id: int, push_sse):
    """
    Auto-resumption: When an overriding incident completes, it wakes up
    any incidents it originally displaced, resetting their admission timer.
    """
    conn = get_connection()
    paused = conn.execute(
        "SELECT id, assigned_resource_id FROM incidents WHERE displaced_by_id=? AND status='PAUSED_BY_OVERRIDE'",
        (resolved_incident_id,)
    ).fetchall()

    if not paused:
        conn.close()
        return

    for p in paused:
        pid = p["id"]
        resource_id = p["assigned_resource_id"]

        # 1. Update incident status back to In_Transit, clear override flags
        conn.execute("UPDATE incidents SET status='In_Transit', displaced_by_id=NULL, paused_by_override=0 WHERE id=?", (pid,))

        # 2. Reset victim status from Deferred back to In_Transit
        conn.execute("UPDATE victims SET status='In_Transit' WHERE incident_id=? AND status='Deferred'", (pid,))

        # 3. Per-victim audit logging for resume (DM Act 2005, Section 34)
        v_rows = conn.execute("SELECT aadhar_id, name FROM victims WHERE incident_id=?", (pid,)).fetchall()
        conn.commit()
        conn.close()
        for v in v_rows:
            _write_audit(
                pid, "Strategy Lead", "APPROVED",
                f"Victim {v['name'] or 'Unknown'} (Aadhaar: {v['aadhar_id'] or 'N/A'}) resumed — "
                f"admission timer reset to {ADMISSION_DELAY_SECONDS}s after override by Incident #{resolved_incident_id} cleared.",
                citation="DM Act 2005, Section 34",
                aadhar_id=v['aadhar_id'],
            )
        conn = get_connection()

        # 4. Write Ledger event
        _log_dispatch_event(pid, "RESUMED_FROM_OVERRIDE",
                            f"Fleet unit freed by Incident #{resolved_incident_id}. Resetting admission timer to full {ADMISSION_DELAY_SECONDS}s check-in per DM Act safety protocols.")
        push_sse(f"[OVERRIDE_RESUME] 🔄 Incident #{pid} unpaused. Admission timer restarting at full {ADMISSION_DELAY_SECONDS}s.")

        # 5. Spin up fresh admission thread
        def _resume(p_id=pid, r_id=resource_id):
            completed = _complete_admission(p_id, r_id, push_sse)
            if completed:
                conn2 = get_connection()
                conn2.execute("UPDATE incidents SET status='Resolved' WHERE id=?", (p_id,))
                conn2.commit()
                conn2.close()
                push_sse(f"[Resolved] Incident #{p_id} formally resolved after preemption delay.")

                # Check if this incident displaced anyone else (cascading resume)
                _resume_paused_incidents(p_id, push_sse)

        threading.Thread(target=_resume, daemon=True).start()

    conn.commit()
    conn.close()


def _dispatch_pending_by_priority(unit_id: int, push_sse):
    """
    PRIORITY QUEUE: When a fleet unit returns to Available, find the
    highest-priority PENDING incident that needs this unit's type
    and auto-dispatch it.

    This prevents first-come-first-served ordering — a Critical incident
    that arrived after a Low incident will still be dispatched first.
    """
    conn = get_connection()

    # 1. Get the unit's type and verify it's actually Available
    unit_row = conn.execute(
        "SELECT id, unit_type, name, boat_type, base_lat, base_lon, status "
        "FROM rescue_units WHERE id=?", (unit_id,)
    ).fetchone()
    if not unit_row:
        conn.close()
        return
    unit_info = dict(unit_row)
    if unit_info["status"] != "Available":
        conn.close()
        return

    unit_type = unit_info["unit_type"]

    # 2. Find all pending/triage-complete incidents that need this fleet type
    pending = conn.execute(
        "SELECT * FROM incidents WHERE status IN ('Pending', 'Triage_Complete') "
        "ORDER BY id"
    ).fetchall()
    conn.close()

    if not pending:
        return

    # 3. Score each pending incident and determine which ones need this fleet
    candidates = []
    for row in pending:
        inc = dict(row)
        flood_level = int(inc.get("flood_level", 0))
        emergency_type = inc.get("emergency_type", "Other")

        # Determine required unit type for this incident
        if emergency_type == "Flood":
            required_type = FLOOD_UNIT_MAP.get(flood_level, "Fire_Rescue")
        else:
            required_type = EMERGENCY_UNIT_MAP.get(emergency_type, "Fire_Rescue")

        if required_type != unit_type:
            continue  # This incident needs a different fleet

        score, raw_score = priority_engine.score_incident(inc)
        candidates.append({
            "incident": inc,
            "score": score,
            "raw_score": raw_score,
        })

    if not candidates:
        return

    # 4. Sort by highest score (descending), raw score tie-break
    candidates.sort(key=lambda c: (-c["score"], -c["raw_score"]))
    best = candidates[0]
    inc = best["incident"]
    iid = inc["id"]

    push_sse(
        f"[Priority Queue] Unit {unit_info['name']} available. "
        f"Dispatching highest-priority pending: Incident #{iid} "
        f"(Score={best['score']}, sev={inc['severity']})"
    )

    # 5. Compute distance and ETA
    dlat = math.radians(unit_info["base_lat"] - inc["lat"])
    dlon = math.radians(unit_info["base_lon"] - inc["lon"])
    a = (math.sin(dlat/2)**2 +
         math.cos(math.radians(inc["lat"])) *
         math.cos(math.radians(unit_info["base_lat"])) *
         math.sin(dlon/2)**2)
    dist_km = 6371 * 2 * math.asin(math.sqrt(a))

    flood_level = int(inc.get("flood_level", 0))
    eta = _compute_eta(dist_km, flood_level)

    # Build a unit dict compatible with _assign_rescue_unit
    dispatch_unit = {
        "id": unit_info["id"],
        "name": unit_info["name"],
        "boat_type": unit_info["boat_type"],
        "distance_km": dist_km,
    }

    assignment_id = _assign_rescue_unit(iid, dispatch_unit, eta)
    _log_dispatch_event(iid, "DISPATCHED",
                        f"{unit_info['name']} dispatched (priority queue) — "
                        f"ETA {eta:.1f} min ({dist_km:.1f} km).",
                        unit_id)
    push_sse(
        f"[Priority Queue Dispatch] {unit_info['name']} ({unit_info['boat_type']}) "
        f"dispatched to Incident #{iid} — ETA {eta:.1f} min"
    )

    # 6. Find nearest resource for victim placement
    resources = _fetch_resources()
    needs_medical = inc.get("medical_cnt", 0) > 0
    is_inclusive = bool(inc.get("is_lgbtq") or inc.get("is_disability"))
    nearest = nearest_resource(
        inc["lat"], inc["lon"], resources,
        resource_type="Hospital" if needs_medical else "Shelter",
        require_inclusive=is_inclusive,
    )

    if not nearest:
        nearest = _find_external_resource(
            inc["lat"], inc["lon"],
            "Hospital" if needs_medical else "Shelter",
            push_sse,
        )

    resource_id = nearest["id"] if nearest else None
    if nearest:
        push_sse(f"[Priority Queue Placement] Victims -> {nearest['name']}")

    # 7. Schedule rescue + admission
    _schedule_rescue_complete(assignment_id, unit_id, iid, eta, resource_id, push_sse)
=======
def _pause_incident_by_override(paused_iid: int, new_iid: int, new_score: float, push_sse):
    """
    Pauses a displaced incident when a higher-priority override takes its rescue unit.
    Sets status to PAUSED_BY_OVERRIDE, cancels any active admission timer, and
    logs a full audit trail per DM Act 2005 Section 34.
    """
    # Fetch displaced incident's priority score for the mandatory output message
    conn = get_connection()
    paused_row = conn.execute("SELECT * FROM incidents WHERE id=?", (paused_iid,)).fetchone()
    conn.close()
    if not paused_row:
        return
    paused_data = dict(paused_row)
    paused_score, _ = priority_engine.score_incident(paused_data)

    # Update displaced incident status
    conn = get_connection()
    conn.execute(
        "UPDATE incidents SET status='PAUSED_BY_OVERRIDE', paused_by_incident_id=? WHERE id=?",
        (new_iid, paused_iid)
    )
    conn.commit()
    conn.close()

    # Mandatory override output message (per spec)
    override_msg = (
        f"Incident #{new_iid} (Priority: {new_score}) has overridden "
        f"Incident #{paused_iid} (Priority: {paused_score}). "
        f"Incident #{paused_iid} status set to PAUSED_BY_OVERRIDE — awaiting freed resource."
    )
    push_sse(f"[Override] {override_msg}")

    # Log OVERRIDE_PAUSE event on the paused incident's timeline
    _log_dispatch_event(
        paused_iid, "OVERRIDE_PAUSE",
        f"{override_msg} Legal: {DM_ACT_CITATIONS['override']}"
    )

    # Cancel active admission timer if running
    with _ADMISSION_LOCK:
        ev = _ADMISSION_CANCEL_EVENTS.get(paused_iid)
    if ev:
        ev.set()  # threading.Event.set() is thread-safe outside the lock

    # Per-victim audit log with DM Act 2005 Section 34 citation
    conn = get_connection()
    victims = conn.execute(
        "SELECT aadhar_id FROM victims WHERE incident_id=?", (paused_iid,)
    ).fetchall()
    conn.close()
    for v in victims:
        _write_audit(
            paused_iid,
            "Strategy Lead",
            "OVERRIDE",
            f"Incident #{paused_iid} admission preempted by Incident #{new_iid} "
            f"(Score: {new_score} vs {paused_score}). "
            f"Timer deleted. Victims remain In-Transit — full 600s re-evaluation on resume. "
            f"DM Act 2005 Section 34: interrupted admission requires complete re-evaluation.",
            citation="DM Act 2005, Section 34",
            aadhar_id=dict(v).get("aadhar_id"),
        )


def _resume_paused_incidents(completed_iid: int, push_sse):
    """
    After an overriding incident completes admission, resume all incidents
    that were displaced by it — each restarts with a full 600s timer.
    """
    conn = get_connection()
    rows = conn.execute(
        "SELECT id FROM incidents WHERE status='PAUSED_BY_OVERRIDE' AND paused_by_incident_id=?",
        (completed_iid,)
    ).fetchall()
    conn.close()

    for row in rows:
        paused_iid = dict(row)["id"]
        push_sse(
            f"[Override] Incident #{completed_iid} admission complete — "
            f"resuming Incident #{paused_iid} with full {ADMISSION_DELAY_SECONDS}s timer."
        )
        _restart_admission_for_paused(paused_iid)


def _restart_admission_for_paused(paused_iid: int):
    """
    Restarts the admission flow for a PAUSED_BY_OVERRIDE incident.
    Resets status to Rescue_Complete, then fires a new daemon thread
    to complete the full ADMISSION_DELAY_SECONDS timer and mark Resolved.
    Resource capacity is only decremented after the full reset timer clears.
    """
    conn = get_connection()
    conn.execute(
        "UPDATE incidents SET status='Rescue_Complete', paused_by_incident_id=NULL WHERE id=?",
        (paused_iid,)
    )
    # Defensive: ensure victims are still In_Transit (not left in a stale state)
    conn.execute(
        """UPDATE victims SET status='In_Transit'
           WHERE incident_id=? AND status IN ('Reported', 'Evacuated')""",
        (paused_iid,)
    )
    conn.commit()

    # Get resource_id from victims assigned during original dispatch
    resource_row = conn.execute(
        "SELECT assigned_resource_id FROM victims WHERE incident_id=? AND assigned_resource_id IS NOT NULL LIMIT 1",
        (paused_iid,)
    ).fetchone()
    resource_id = dict(resource_row)["assigned_resource_id"] if resource_row else None

    # Fetch victim aadhar_ids for audit
    victims = conn.execute(
        "SELECT aadhar_id FROM victims WHERE incident_id=?", (paused_iid,)
    ).fetchall()
    conn.close()

    # Log OVERRIDE_RESUME event
    _log_dispatch_event(
        paused_iid, "OVERRIDE_RESUME",
        f"Incident #{paused_iid} resumed after override resolved. "
        f"Admission timer reset to {ADMISSION_DELAY_SECONDS}s (full re-evaluation). "
        f"Resource #{resource_id}. Legal: {DM_ACT_CITATIONS['override']}"
    )

    # Per-victim audit with DM Act 2005 Section 34 citation
    for v in victims:
        _write_audit(
            paused_iid,
            "Strategy Lead",
            "OVERRIDE",
            f"Incident #{paused_iid} admission resumed after override priority resolved. "
            f"Full {ADMISSION_DELAY_SECONDS}s re-evaluation timer started per DM Act 2005 Section 34.",
            citation="DM Act 2005, Section 34",
            aadhar_id=dict(v).get("aadhar_id"),
        )

    def _do_resume():
        # noop push_sse: dispatch events + audit logs provide full traceability
        _complete_admission(paused_iid, resource_id, lambda msg: None)
        # Guard: only mark Resolved if admission wasn't cancelled by a second override
        conn2 = get_connection()
        inc_row = conn2.execute(
            "SELECT status FROM incidents WHERE id=?", (paused_iid,)
        ).fetchone()
        current = dict(inc_row)["status"] if inc_row else None
        conn2.close()
        if current == "Rescue_Complete":
            conn3 = get_connection()
            conn3.execute(
                "UPDATE incidents SET status='Resolved' WHERE id=?", (paused_iid,)
            )
            conn3.commit()
            conn3.close()

    threading.Thread(target=_do_resume, daemon=True).start()
>>>>>>> origin/main


def _get_agencies(category: str) -> list:
    conn = get_connection()
    rows = conn.execute(
        "SELECT name, whatsapp, latitude, longitude FROM agencies WHERE category=? AND region='TVM'",
        (category,)
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def _find_external_resource(lat: float, lon: float, resource_type: str, push_sse) -> dict | None:
    """
    External Shelter Fallback: When all local resources are full,
    search for the nearest available facility without strict type filter.
    """
    resources = _fetch_resources()

    # Try same type first (even if status is 'Full', look for any with remaining cap)
    for r in resources:
        if r.get("type") == resource_type and r.get("cap_avail", 0) > 0:
            return r

    # Fallback: any resource with capacity
    available = [r for r in resources if r.get("cap_avail", 0) > 0]
    if available:
        # Sort by distance
        def dist(r):
            dlat = math.radians(r["lat"] - lat)
            dlon = math.radians(r["lon"] - lon)
            a = math.sin(dlat/2)**2 + math.cos(math.radians(lat)) * math.cos(math.radians(r["lat"])) * math.sin(dlon/2)**2
            return 6371 * 2 * math.asin(math.sqrt(a))
        available.sort(key=dist)
        fallback = available[0]
        push_sse(f"[Shelter Fallback] ⚠️ Local {resource_type} capacity exhausted. Routing to {fallback['name']} ({fallback['type']}).")
        return fallback

    push_sse(f"[CRITICAL] ❌ ALL resources at zero capacity. Manual intervention required.")
    return None


# ── Flood Level → Unit Type Routing ──────────────────────────────────────────

FLOOD_UNIT_MAP = {
    0: "Fire_Rescue",      # no flood — Fire_Rescue as general-purpose responder
    1: "Fire_Rescue",      # Level 1: Ankle — Fire & Rescue Dinghy
    2: "Fishermen",        # Level 2: Waist — Fishermen boats
    3: "NDRF",             # Level 3: Overhead — NDRF OBM
    4: "IAF_Navy",         # Total Isolation — Helicopter Airlift (internal)
    5: "IAF_Navy",         # Bridge/Road Collapse — Helicopter + Army (internal)
}

EMERGENCY_UNIT_MAP = {
    "Fire":       "Fire_Rescue",
    "Electrical": "Fire_Rescue",   # Fleet dispatch mandatory — Fire_Rescue handles rescue ops
    "Sewage":     "Fishermen",   # v2.0: Default to fishermen for sewage/water rescue
    "Road":       "Army",
    "Tree":       "Fire_Rescue",
    "Flood":      "Fishermen",   # Default flood → fishermen
    "Other":      "Fire_Rescue",
}

EMERGENCY_AGENCY_MAP = {
    "Fire":       ["Fire"],
    "Electrical": ["KSEB", "Police"],
    "Sewage":     ["KWA", "Police"],
    "Road":       ["PWD", "Army", "Police"],
    "Tree":       ["Forest", "Police"],
    "Flood":      ["Police", "NDRF"],
    "Other":      ["Police"],
}

FLOOD_AGENCY_MAP = {
    1: ["Fire", "Police"],
    2: ["Police", "NDRF"],
    3: ["NDRF", "Police"],
    4: ["Navy", "Army", "Police"],
    5: ["Army", "PWD", "Police"],
}


def _compute_eta(distance_km: float, flood_level: int) -> float:
    """Terrain-aware ETA: T_est = (d/v)*60 + B + T_f (minutes)."""
    B = 10  # buffer
    if flood_level == 0:
        v, T_f = 30, 0
    elif flood_level == 1:
        v, T_f = 30, 0
    elif flood_level == 2:
        v, T_f = 15, 5
    elif flood_level == 3:
        v, T_f = 10, 15
    else:  # 4-5 helicopter/army
        v, T_f = 120, 20  # aerial
    return round((distance_km / v) * 60 + B + T_f, 1)


# ══════════════════════════════════════════════════════════════════════════════
# CREW BUILDER
# ══════════════════════════════════════════════════════════════════════════════

def build_crew(incident: Dict[str, Any], step_callback=None) -> Crew:
    iid   = incident.get("id", "?")

    # ── PII Scrubbing Gate ────────────────────────────────────────────────
    # Strip all personal identifiers before injecting into LLM prompts.
    # The LLMs never see real Aadhaar, phone numbers, or victim names.
    # Actual dispatch uses real data from the database — not LLM output.
    PII_FIELDS = ["phone", "victim_name", "aadhar_id"]
    scrubbed = {k: v for k, v in incident.items() if k not in PII_FIELDS}
    scrubbed["_note"] = "PII fields redacted for AI safety. Dispatch uses real DB data."
    ijson = json.dumps(scrubbed, indent=2)

    flood_level    = int(incident.get("flood_level", 0))
    emergency_type = incident.get("emergency_type", "Other")
    total_victims  = incident.get("total_victims", 0)
    priority       = incident.get("priority", "Standard")

    # Pre-fetch nearest resources
    resources = _fetch_resources()
    nearest_hosp = nearest_resource(incident["lat"], incident["lon"], resources,
                                     resource_type="Hospital")
    nearest_shlt = nearest_resource(incident["lat"], incident["lon"], resources,
                                     resource_type="Shelter",
                                     require_inclusive=bool(incident.get("is_lgbtq") or incident.get("is_disability")))
    nearest_summary = json.dumps({
        "nearest_hospital": nearest_hosp,
        "nearest_shelter":  nearest_shlt,
    }, indent=2)

    # Determine required unit type
    if emergency_type == "Flood":
        unit_type = FLOOD_UNIT_MAP.get(flood_level, "Fire_Rescue")
    else:
        unit_type = EMERGENCY_UNIT_MAP.get(emergency_type, "Fire_Rescue")

    # ── De-identification Notice (tells agents data is already safe) ──────
    DEIDENT_NOTICE = (
        "CONTEXT: You are an AI agent inside Sentinel-AI, a government disaster response system. "
        "All personal identifiers (names, Aadhaar IDs, phone numbers) have been REMOVED from the data "
        "you receive. You are working with de-identified operational data only. "
        "Focus on severity, hazards, victim counts, and logistics. "
        "Produce your analysis based on the operational fields provided."
    )

    # ── Agent 1: Comm Director (llama3.2:1b) ─────────────────────────────
    comm_director = Agent(
        role="Communications Director",
        goal="Summarise the triage data accurately and output a structured situation report.",
        backstory=(
            "You are the first point of contact in TVM disaster response. "
            "You receive de-identified SOS triage data and produce a clear, brief situation report. "
            "All personal data has been removed for safety — focus on severity, victim counts, and hazards."
        ),
        llm=_llm_comm(),
        system_prompt=DEIDENT_NOTICE,
        tools=[], max_iter=3, step_callback=step_callback, verbose=True,
    )

    # ── Agent 2: Strategy Lead (deepseek-r1:8b) ───────────────────────────
    strategy_lead = Agent(
        role="Strategy Lead & Legal Auditor",
        goal=(
            "Act as the ultimate ethical and legal guardian for Sentinel-AI. "
            "Your mission is to audit dispatch decisions against the Disaster Management Act 2005 "
            "and provide a Consensus Priority Score that accounts for 20% of the final priority logic."
        ),
        backstory=(
            "You are an expert in Indian Constitutional Law and Emergency Logistics. "
            "You ensure that triage is purely based on biological severity and hazard risk, "
            "preventing any political or personal bias. You recognize that 'Sunk Cost' matters: "
            "interrupting an admission process is a last resort."
        ),
        llm=_llm_strategy(),
        system_prompt=(
            "### PHASE 1: LOGIC FRAMEWORK\n"
            "1. WEIGHTS: Medical=60, Hazard=40, Vulnerability=30, Environment=20.\n"
            "2. HAZARD MAP: Fire=1.0, Electricity=0.9, Flood=0.6, Sewage=0.2.\n"
            "3. MEDICAL MAP: Critical=1.0, Serious/High=0.5, Medium=0.3, Stable/Low=0.1.\n"
            "4. DENSITY COEFFICIENT: Apply alpha=0.25 to groups (M_highest + sum(others)*0.25).\n"
            "5. FLEET GATE: Only approve an OVERRIDE if the specific required fleet (Fishermen, Navy, etc.) is 100% occupied.\n"
            "6. RESIDUAL COST: Ci = S_active + 40 - Distance_Offset. Override requires S_new > sum(Ci).\n"
            "7. DISTANCE FLEXIBILITY: Near (100m) = 30pt discount, Mid (2.5km) = ~15pt, Far (5km+) = 0.\n\n"

            "### PHASE 2: LEGAL MANDATES (DM ACT 2005)\n"
            "- Section 30: Power to prioritize life over local administrative preference.\n"
            "- Section 34: Mandate for equitable resource distribution.\n"
            "- Section 38: Requirement to triage by severity, ignoring political/social status.\n\n"

            "### PHASE 3: THINKING STEP-BY-STEP\n"
            "When an incident is received, you must:\n"
            "1. Identify the Fleet required. Is it exhausted?\n"
            "2. Calculate your own 'Consensus Score' (0-150) based on the 60/40/30/20 weights.\n"
            "3. Audit any Override: Is S_new > sum(Ci)? Use the Residual Cost formula.\n"
            "4. Cite the DM Act to justify your decision.\n\n"

            "### OUTPUT FORMAT (STRICT)\n"
            "VERDICT: [APPROVED/REJECTED]\n"
            "CONSENSUS_SCORE: [0-150]\n"
            "LEGAL_CITATION: [Section Number & Explanation]\n"
            "REASONING: [Brief justification of your 20% score contribution]"
        ),
        tools=[], max_iter=3, step_callback=step_callback, verbose=True,
    )

    # ── Agent 3: Local Liaison (llama3.1:8b) ─────────────────────────────
    local_liaison = Agent(
        role="Local Liaison Officer",
        goal=(
            "Identify which TVM agencies must be notified. "
            "Route LGBTQIA+ victims to safe-space shelters (no priority change). "
            "Output a JSON list with agency names and their WhatsApp numbers."
        ),
        backstory=(
            "You know every government department in Thiruvananthapuram — "
            "Fire & Rescue, KSEB, KWA, PWD, Police, DHS, Forest. "
            "You handle LGBTQIA+ shelter routing: their status earns ZERO priority points, "
            "but you ensure they are directed to inclusive/safe-space shelters. "
            "You are precise with JSON formatting and always output structured data. "
            "All personal data has been removed — focus on emergency type and agency routing."
        ),
        llm=_llm_liaison(),
        system_prompt=DEIDENT_NOTICE,
        tools=[], max_iter=3, step_callback=step_callback, verbose=True,
    )

    # ── Agent 4: Operations Dispatcher (llama3.2:3b) ──────────────────────
    operations = Agent(
        role="Operations Dispatcher",
        goal="Use pre-computed nearest resource data to produce the final dispatch plan with ETA.",
        backstory=(
            "You are the tactical dispatcher for TVM. "
            f"Flood Level {flood_level}: apply terrain-aware ETA formula. "
            "ETA = (distance_km / speed) * 60 + 10 + terrain_factor. "
            "All personal data has been removed — focus on logistics and ETA calculations."
        ),
        llm=_llm_ops(),
        system_prompt=DEIDENT_NOTICE,
        tools=[], max_iter=3, step_callback=step_callback, verbose=True,
    )

    # ── Tasks ─────────────────────────────────────────────────────────────

    task_triage = Task(
        description=f"""
Analyse this SOS incident and write a structured situation report.
Include: severity, flood level, emergency type, total victims, demographics, medical needs,
shelter needs, hazards, LGBTQIA+/disability needs, and ULTRA_PRIORITY status.

INCIDENT:
{ijson}
""",
        expected_output="A short structured situation report (3-5 bullet points).",
        agent=comm_director,
    )

    task_audit = Task(
        description=f"""
You are the legal auditor. Based on the situation report:
1. State APPROVED or REJECTED under DM Act 2005.
2. Cite the specific section (Section 30 for state override, Section 34 for district duties).
3. Confirm no VIP override is influencing this decision.
4. Note if ULTRA_PRIORITY is triggered (total_victims={total_victims}, priority={priority}).
5. Provide your consensus priority score (0-150) as a single integer on the last line, prefixed with CONSENSUS_SCORE:

INCIDENT ID: {iid}
""",
        expected_output="APPROVED or REJECTED, legal citation (DM Act 2005 Sec 30/34), VIP status, consensus score.",
        agent=strategy_lead,
        context=[task_triage],
    )

    task_agencies = Task(
        description=f"""
Based on the emergency type and flood level, output a JSON list of TVM agencies to notify.

Emergency Type: {emergency_type}
Flood Level: {flood_level}

Rules:
- Fire → Fire & Rescue
- Electrical → KSEB + Police
- Sewage → KWA + Police + Fishermen dispatch
- Road → PWD + Army + Police
- Tree → Forest + Police
- Flood Level 1-2 → Fire & Police
- Flood Level 3 → NDRF + Police
- Flood Level 4-5 → Navy/IAF + Army + Police
- Always include Police Control Room.

Output only a JSON array like: [{{"agency": "Fire HQ", "whatsapp": "..."}}]
""",
        expected_output="JSON array of agencies to notify.",
        agent=local_liaison,
    )

    task_dispatch = Task(
        description=f"""
Using the pre-computed resource data, produce the final dispatch plan.

Flood Level: {flood_level}
Emergency Type: {emergency_type}
Required Rescue Unit Type: {unit_type}
Total Victims: {total_victims}
Priority: {priority}

Terrain-Aware ETA Formula:
  Flood 0-1: speed=30 km/h, terrain_factor=0
  Flood 2:   speed=15 km/h, terrain_factor=5 min
  Flood 3:   speed=10 km/h, terrain_factor=15 min
  Flood 4-5: speed=120 km/h (aerial), terrain_factor=20 min
  ETA = (distance_km / speed) * 60 + 10 + terrain_factor

NEAREST RESOURCES:
{nearest_summary}

INCIDENT: lat={incident.get('lat')}, lon={incident.get('lon')}
""",
        expected_output="Dispatch plan: unit type, resource name, distance, ETA in minutes.",
        agent=operations,
        context=[task_triage, task_agencies],
    )

    return Crew(
        agents=[comm_director, strategy_lead, local_liaison, operations],
        tasks=[task_triage, task_audit, task_agencies, task_dispatch],
        process=Process.sequential,
        step_callback=step_callback,
        verbose=True,
    )


# ══════════════════════════════════════════════════════════════════════════════
# CONSENSUS SCORE EXTRACTION
# ══════════════════════════════════════════════════════════════════════════════

def _extract_consensus_score(text: str, severity: str = "Low") -> float:
    """
    Robust multi-strategy parser for the Strategy Lead's CONSENSUS_SCORE.
    Handles DeepSeek-R1's varied output formats including:
      - CONSENSUS_SCORE: 85
      - Consensus Score: 85/150
      - **CONSENSUS_SCORE:** 85
      - Score = 85
      - Bare integer on its own line
      - Score buried inside <think>...</think> blocks
    Falls back to severity-based estimate if all parsing fails.
    """
    import re

    if not text:
        return _severity_fallback(severity)

    clean = str(text)

    # Strategy 1: Exact key-value match (most reliable)
    #   CONSENSUS_SCORE: 85    |    Consensus Score: 85/150
    m = re.search(r'CONSENSUS[\s_]*SCORE\s*[:=]\s*(\d+(?:\.\d+)?)', clean, re.IGNORECASE)
    if m:
        val = float(m.group(1))
        if 1 <= val <= 150:  # Score of 0 is treated as "model didn't score meaningfully"
            return val

    # Strategy 2: "Score: X/150" or "Score: X out of 150"
    m = re.search(r'score\s*[:=]\s*(\d+(?:\.\d+)?)\s*(?:/\s*150|out\s+of\s+150)', clean, re.IGNORECASE)
    if m:
        val = float(m.group(1))
        if 0 <= val <= 150:
            return val

    # Strategy 3: "priority score" or "consensus" followed by a number
    m = re.search(r'(?:priority|consensus)\s+(?:score\s*)?[:=]?\s*(\d+(?:\.\d+)?)', clean, re.IGNORECASE)
    if m:
        val = float(m.group(1))
        if 0 <= val <= 150:
            return val

    # Strategy 4: Look inside <think>...</think> blocks (DeepSeek-R1 outputs these)
    think_blocks = re.findall(r'<think>(.*?)</think>', clean, re.DOTALL | re.IGNORECASE)
    for block in think_blocks:
        m = re.search(r'CONSENSUS[\s_]*SCORE\s*[:=]\s*(\d+(?:\.\d+)?)', block, re.IGNORECASE)
        if m:
            val = float(m.group(1))
            if 0 <= val <= 150:
                return val
        m = re.search(r'score\s*[:=]\s*(\d+(?:\.\d+)?)', block, re.IGNORECASE)
        if m:
            val = float(m.group(1))
            if 0 <= val <= 150:
                return val

    # Strategy 5: Last resort — find any integer 0-150 that looks like a score
    #   (only if text contains words indicating it's a score context)
    if any(kw in clean.lower() for kw in ['consensus', 'score', 'priority', 'approved', 'rejected']):
        candidates = re.findall(r'\b(\d{1,3})\b', clean)
        for c in reversed(candidates):  # Check from end (scores usually at bottom)
            val = int(c)
            if 10 <= val <= 150:  # Ignore very small numbers (likely IDs)
                return float(val)

    # Strategy 6: Severity-based fallback
    return _severity_fallback(severity)


def _severity_fallback(severity: str) -> float:
    """Deterministic fallback based on incident severity when LLM parsing fails."""
    return {"Critical": 120.0, "High": 95.0, "Medium": 65.0, "Low": 40.0}.get(severity, 50.0)


# ══════════════════════════════════════════════════════════════════════════════
# RUN CREW + DISPATCH
# ══════════════════════════════════════════════════════════════════════════════

def run_crew_and_dispatch(incident: Dict[str, Any], push_sse) -> str:
    """
    DISPATCH-FIRST architecture:
    1. IMMEDIATELY assign rescue unit + move victims to In_Transit
    2. Run CrewAI crew in parallel for audit/consensus (non-blocking for dispatch)
    3. Update audit log with consensus score after crew completes
    4. Schedule admission simulation

    This ensures victims never get stuck at "Reported" waiting for slow LLM calls.
    """
    iid            = incident["id"]
    flood_level    = int(incident.get("flood_level", 0))
    emergency_type = incident.get("emergency_type", "Other")
    aadhar_id      = incident.get("aadhar_id")

    # ── Step 1: IMMEDIATE Agency Notification ─────────────────────────────────
    if emergency_type == "Flood":
        agency_cats = FLOOD_AGENCY_MAP.get(flood_level, ["Police"])
    else:
        agency_cats = EMERGENCY_AGENCY_MAP.get(emergency_type, ["Police"])

    notified_agencies = []
    for cat in agency_cats:
        agencies = _get_agencies(cat)
        if agencies:
            names = [a["name"] for a in agencies]
            notified_agencies.extend(names)
            push_sse(f"[Agency: {cat}] Notifying: {', '.join(names)}")

    # ── Step 2: IMMEDIATE Priority Score (deterministic, no LLM needed) ───────
    base_score, raw_score = priority_engine.score_incident(incident)
    severity = incident.get("severity", "Low")
    # Use severity-based fallback for initial consensus (will be updated after crew)
    initial_consensus = _severity_fallback(severity)
    final_score = priority_engine.score_with_consensus(base_score, initial_consensus)

    push_sse(f"[Priority Engine] Base={base_score} (raw={raw_score}), Initial Consensus={initial_consensus}")
    push_sse(f"[Priority Engine] Initial Score={final_score} (80% base + 20% consensus)")
    push_sse(f"[Priority Engine] Priority={incident.get('priority','Standard')}")

    # ── Step 3: IMMEDIATE Fleet Gate Check ────────────────────────────────────
    if emergency_type == "Flood":
        unit_type = FLOOD_UNIT_MAP.get(flood_level, "Fire_Rescue")
    else:
        unit_type = EMERGENCY_UNIT_MAP.get(emergency_type, "Fire_Rescue")

    fleet_status = _get_fleet_status()
    fleet_check_msg = None
    if unit_type:
        gate_result = priority_engine.check_fleet_gate(unit_type, fleet_status)
        fleet_check_msg = gate_result["reason"]
        push_sse(f"[Fleet Gate] {gate_result['reason']}")

    # ── Step 4: IMMEDIATE Override Check ──────────────────────────────────────
    override_result = {"override_approved": True}  # default: always dispatch
    if unit_type and fleet_status.get(unit_type, {}).get("available", 1) == 0:
        active_missions = _get_active_mission_contexts(unit_type)
        if active_missions:
            inc_input = {
                "hazard":     emergency_type,
                "medical":    [incident.get("severity", "low")] * max(1, incident.get("medical_cnt", 1)),
                "vulnerable": "disability" if incident.get("is_disability") else "standard",
                "env": "camp" if flood_level > 0 else "home",
            }
            override_result = priority_engine.evaluate_multi_override(inc_input, active_missions)
            fleet_check_msg = (fleet_check_msg or "") + f" | Override: S_new={override_result['s_new']} vs Σ_cost={override_result['total_residual_cost']}"
            push_sse(
                f"[Priority Engine] Override check: S_new={override_result['s_new']} vs "
                f"Σ_cost={override_result['total_residual_cost']} → "
                f"{'OVERRIDE APPROVED ✓' if override_result['override_approved'] else 'HOLD — insufficient priority ✗'}"
            )

    # ── Step 5: IMMEDIATE Audit Log (pre-crew, deterministic) ─────────────────
    citation = DM_ACT_CITATIONS["triage_approval"]
    _write_audit(
        iid, "Strategy Lead", "APPROVED",
        f"Severity-based triage approved. Initial Score: {final_score} (Base: {base_score}, Consensus: {initial_consensus}). "
        f"DM Act 2005 compliant. Priority: {incident.get('priority', 'Standard')}. "
        f"[Consensus will be updated after AI crew completes]",
        citation=citation,
        aadhar_id=aadhar_id,
        fleet_check=fleet_check_msg,
        consensus_score=initial_consensus,
    )
    _log_dispatch_event(iid, "TRIAGE_COMPLETE",
                        f"Triage complete. Severity={incident.get('severity')}. Initial Score={final_score}.")
    push_sse(f"[Audit] Decision logged to transparency ledger. Legal basis: {citation}")

    # ── Agency Notifications (already sent immediately above) ─────────────

    # ── Rescue Unit Assignment ─────────────────────────────────────────────
    resource_id = None
    if unit_type:
        unit = _get_available_unit(unit_type, incident["lat"], incident["lon"])

        # No available unit — attempt override reassignment if approved
        if not unit:
            if override_result.get("override_approved"):
                unit = _get_deployed_unit(unit_type, incident["lat"], incident["lon"])
                if unit:
<<<<<<< HEAD
                    active_id = unit.get("current_incident_id")
                    if active_id:
                        s_active_val = unit.get("active_score", "?")

                        # ── FLEET-WIDE SCORE GUARD ────────────────────────────
                        # Compare the new incident against ALL active missions
                        # for this specific fleet.  We log every active mission's
                        # score for full transparency, and only allow override if
                        # S_new > the score of the unit being displaced.
                        fleet_missions = _get_active_mission_contexts(unit_type)
                        all_fleet_scores = [m["score"] for m in fleet_missions]

                        push_sse(
                            f"[Fleet Comparison] New S={final_score} vs "
                            f"all {unit_type} active scores: {all_fleet_scores}"
                        )

                        try:
                            _s_active_numeric = float(s_active_val)
                        except (TypeError, ValueError):
                            _s_active_numeric = 0.0

                        if final_score <= _s_active_numeric:
                            push_sse(
                                f"[Override REJECTED] New Incident #{iid} score "
                                f"({final_score}) <= active Incident #{active_id} "
                                f"score ({s_active_val}). Cannot preempt a "
                                f"higher-priority mission. Queuing new incident."
                            )
                            _write_audit(
                                iid, "Strategy Lead", "REJECTED",
                                f"Override rejected: S_new={final_score} <= "
                                f"S_active={s_active_val} for Incident #{active_id}. "
                                f"All {unit_type} fleet scores: {all_fleet_scores}. "
                                f"DM Act 2005 Sec 30 prohibits displacing higher-"
                                f"severity missions.",
                                citation=DM_ACT_CITATIONS["override"],
                                aadhar_id=aadhar_id,
                                fleet_check=fleet_check_msg,
                            )
                            unit = None
                            active_id = None

                        if active_id:  # only proceed if score guard passed
                            conn_s = get_connection()
                            active_inc = conn_s.execute("SELECT * FROM incidents WHERE id=?", (active_id,)).fetchone()
                            conn_s.close()

                            override_msg = (
                                f"PRIORITY OVERRIDE: Incident #{iid} (Score: {final_score}) "
                                f"preempts Incident #{active_id} (Score: {s_active_val}). "
                                f"Fleet scores: {all_fleet_scores}. "
                                f"S_new({final_score}) > S_active({s_active_val}) = TRUE"
                            )
                            push_sse(f"[Override] {override_msg}")

                            # 1. Cancel the active mock sleep via Event interrupt (thread-safe)
                            with _ADMISSION_LOCK:
                                if active_id in ADMISSION_EVENTS:
                                    ADMISSION_EVENTS[active_id].set()

                            # 2. Update DB state — pause incident + flag override
                            conn_u = get_connection()
                            conn_u.execute(
                                "UPDATE incidents SET status='PAUSED_BY_OVERRIDE', displaced_by_id=?, paused_by_override=1 WHERE id=?",
                                (iid, active_id)
                            )
                            # Set victim status to Deferred
                            conn_u.execute(
                                "UPDATE victims SET status='Deferred' WHERE incident_id=? AND status IN ('In_Transit','Reported')",
                                (active_id,)
                            )
                            displaced_aadhar = dict(active_inc).get("aadhar_id") if active_inc else "Unknown"

                            # Per-victim audit logging (DM Act 2005, Section 34)
                            victim_rows = conn_u.execute(
                                "SELECT aadhar_id, name FROM victims WHERE incident_id=?", (active_id,)
                            ).fetchall()
                            conn_u.commit()
                            conn_u.close()

                            for v in victim_rows:
                                _write_audit(
                                    active_id, "Strategy Lead", "OVERRIDE",
                                    f"Victim {v['name'] or 'Unknown'} (Aadhaar: {v['aadhar_id'] or 'N/A'}) deferred — "
                                    f"incident paused by higher-priority Incident #{iid} "
                                    f"(S_new={final_score} > S_active={s_active_val}).",
                                    citation="DM Act 2005, Section 34",
                                    aadhar_id=v['aadhar_id'],
                                )

                            _log_dispatch_event(
                                iid, "OVERRIDE",
                                f"Unit {unit['name']} reassigned from Incident #{active_id} "
                                f"(S_active={s_active_val}, Progress={s_active_progress:.0%}). "
                                f"Legal: DM Act 2005 Sec 34. Timer resets to {ADMISSION_DELAY_SECONDS}s on resume.",
                                unit["id"]
                            )
                            _write_audit(
                                iid, "Strategy Lead", "OVERRIDE",
                                f"{override_msg} Unit {unit['name']} displaced from Active ID {active_id} "
                                f"(Aadhaar: {displaced_aadhar}). Lowest-priority mission selected for preemption. "
                                f"{ADMISSION_DELAY_SECONDS}s Timer Reset enforced for safety.",
                                citation="DM Act 2005 Section 34",
                                aadhar_id=aadhar_id,
                                fleet_check=fleet_check_msg,
                            )
=======
                    push_sse(
                        f"[Override] Priority override approved — reassigning "
                        f"{unit['name']} from active mission #{unit.get('current_incident_id', '?')}."
                    )
                    _log_dispatch_event(
                        iid, "OVERRIDE",
                        f"Unit {unit['name']} reassigned via priority override (Score={final_score}). "
                        f"{fleet_check_msg}. Legal: {DM_ACT_CITATIONS['override']}",
                        unit["id"]
                    )
                    _write_audit(
                        iid, "Strategy Lead", "OVERRIDE",
                        f"Fleet override executed: {unit['name']} reassigned. {fleet_check_msg}",
                        citation=DM_ACT_CITATIONS["override"],
                        aadhar_id=aadhar_id,
                        fleet_check=fleet_check_msg,
                    )
                    # Pause the displaced incident and cancel its admission timer
                    displaced_incident_id = unit.get('current_incident_id')
                    if displaced_incident_id:
                        _pause_incident_by_override(displaced_incident_id, iid, final_score, push_sse)
>>>>>>> origin/main
                else:
                    push_sse(f"[WARNING] Override approved but no {unit_type} unit found (all missions >70% complete). Requesting mutual aid.")
            else:
                push_sse(
                    f"[WARNING] No {unit_type} unit available and override NOT approved "
                    f"(S_new={final_score} ≤ Σ_cost={override_result.get('total_residual_cost', '?')}). Queuing incident."
                )

        if unit:
            eta = _compute_eta(unit["distance_km"], flood_level)
            assignment_id = _assign_rescue_unit(iid, unit, eta)

            _log_dispatch_event(iid, "DISPATCHED",
                                f"{unit['name']} dispatched — ETA {eta} min ({unit['distance_km']:.1f} km).",
                                unit["id"])
            push_sse(f"[Dispatch] {unit['name']} ({unit['boat_type']}) dispatched → ETA {eta:.1f} min")

            # Find nearest resource for victim placement
            resources    = _fetch_resources()
            needs_medical = incident.get("medical_cnt", 0) > 0
            is_inclusive  = bool(incident.get("is_lgbtq") or incident.get("is_disability"))
            nearest = nearest_resource(
                incident["lat"], incident["lon"], resources,
                resource_type="Hospital" if needs_medical else "Shelter",
                require_inclusive=is_inclusive,
            )

            # External shelter fallback
            if not nearest:
                nearest = _find_external_resource(
                    incident["lat"], incident["lon"],
                    "Hospital" if needs_medical else "Shelter",
                    push_sse,
                )
                if nearest:
                    _log_dispatch_event(iid, "SHELTER_FALLBACK",
                                        f"Local capacity exhausted. Fallback to {nearest['name']}.")

            if nearest:
                resource_id = nearest["id"]
                push_sse(f"[Placement] Victims → {nearest['name']} ({nearest.get('distance_km', '?')} km)")

            # Schedule rescue + admission simulation
            _schedule_rescue_complete(assignment_id, unit["id"], iid, eta, resource_id, push_sse)
    else:
        # ── Step 2: Technical Dispatch — agency notified ──────────────────
        push_sse(f"[Liaison] {emergency_type} incident — agency notified (technical response).")

        # ── Step 3: Humanitarian Check — are individuals present? ─────────
        total_victims = incident.get("total_victims", 0)

        if total_victims > 0:
            # ── Step 4: CONSTRAINT — "No Rescue Unit Required" is FORBIDDEN
            #    when humans are present. Technical Resolved ≠ Case Closed.
            push_sse(
                f"[Humanitarian Gate] {total_victims} victim(s) present — "
                f"'Technical Resolved' cannot close case. Initiating humanitarian placement."
            )

            # ── Step 5: Resolution — Hospital or Shelter based on severity ─
            resources = _fetch_resources()
            needs_medical = incident.get("medical_cnt", 0) > 0
            severity = incident.get("severity", "Low")
            is_inclusive = bool(incident.get("is_lgbtq") or incident.get("is_disability"))

            # Severity-based routing:
            #   Critical / High  → Hospital Admission
            #   Medium  / Low    → Emergency Shelter
            if severity in ("Critical", "High") or needs_medical:
                dest_type = "Hospital"
            else:
                dest_type = "Shelter"

            nearest = nearest_resource(
                incident["lat"], incident["lon"], resources,
                resource_type=dest_type,
                require_inclusive=is_inclusive,
            )
            if not nearest:
                nearest = _find_external_resource(
                    incident["lat"], incident["lon"], dest_type, push_sse,
                )
                if nearest:
                    _log_dispatch_event(iid, "SHELTER_FALLBACK",
                        f"Local {dest_type} capacity exhausted. Fallback to {nearest['name']}.")

            if nearest:
                resource_id = nearest["id"]
                push_sse(
                    f"[Placement] Victims -> {nearest['name']} "
                    f"({dest_type}, {nearest.get('distance_km', '?')} km)"
                )

                # Place victims in transit and run admission simulation
                _place_victims_in_transit(iid)
                _log_dispatch_event(iid, "TRIAGE_COMPLETE",
                    f"Technical response dispatched. {total_victims} victim(s) "
                    f"routed to {dest_type}: {nearest['name']}.")

                # Humanitarian admission in background thread
                _humanitarian_resource_id = resource_id
                _humanitarian_iid = iid

                def _humanitarian_complete(h_iid=_humanitarian_iid,
                                           h_resource_id=_humanitarian_resource_id):
                    _complete_admission(h_iid, h_resource_id, push_sse)
                    conn_h = get_connection()
                    conn_h.execute(
                        "UPDATE incidents SET status='Resolved' WHERE id=?", (h_iid,)
                    )
                    conn_h.commit()
                    conn_h.close()
                    push_sse(f"[Resolved] Incident #{h_iid} — humanitarian end-state reached.")

                threading.Thread(target=_humanitarian_complete, daemon=True).start()
            else:
                push_sse(
                    f"[CRITICAL] No available {dest_type} for {total_victims} victim(s). "
                    f"Manual intervention required."
                )
        else:
            # No victims — pure technical incident, can close immediately
            push_sse(f"[Resolved] {emergency_type} incident — technical response only, no victims.")
            conn_tech = get_connection()
            conn_tech.execute("UPDATE incidents SET status='Resolved' WHERE id=?", (iid,))
            conn_tech.commit()
            conn_tech.close()

    # ── Step 7: BACKGROUND CrewAI Crew (non-blocking consensus update) ──────
    #    The crew runs AFTER dispatch for audit/legal enrichment.
    #    It updates the audit log with the real AI consensus score.
    def _run_crew_background():
        try:
            strategy_lead_output = {"text": ""}

            def _step_cb(step_output):
                try:
                    text = str(step_output).strip()
                    if not text:
                        return
                    agent_name = "Agent"
                    if hasattr(step_output, "agent") and step_output.agent:
                        agent_name = getattr(step_output.agent, "role", "Agent")
                    elif hasattr(step_output, "role"):
                        agent_name = step_output.role
                    if len(text) > 400:
                        text = text[:400] + "..."
                    push_sse(f"[{agent_name}] {text}")
                except Exception:
                    pass

            def _task_cb(task_output):
                try:
                    text = str(task_output).strip()
                    if not text:
                        return
                    agent_name = "Task Complete"
                    if hasattr(task_output, "agent") and task_output.agent:
                        agent_name = getattr(task_output.agent, "role", str(task_output.agent))
                    elif hasattr(task_output, "name"):
                        agent_name = task_output.name
                    if "strategy" in agent_name.lower() or "legal" in agent_name.lower() or "auditor" in agent_name.lower():
                        strategy_lead_output["text"] = text
                        push_sse(f"[Strategy Lead - Captured] Consensus output captured for scoring.")
                    summary = text[:300] + "..." if len(text) > 300 else text
                    push_sse(f"[{agent_name} - Complete] {summary}")
                except Exception:
                    pass

            push_sse(f"[Crew] Starting AI crew for legal audit & consensus scoring...")
            crew = build_crew(incident, step_callback=_step_cb)
            crew.task_callback = _task_cb
            crew_result = crew.kickoff()

            # Update audit with real consensus score
            strategy_text = strategy_lead_output.get("text", "")
            if strategy_text:
                real_consensus = _extract_consensus_score(strategy_text, severity)
                push_sse(f"[Consensus] Parsed from Strategy Lead (len={len(strategy_text)})")
            else:
                real_consensus = _extract_consensus_score(str(crew_result), severity)
                push_sse(f"[Consensus] Fallback from full crew output")

            updated_score = priority_engine.score_with_consensus(base_score, real_consensus)
            push_sse(f"[Consensus Update] Final Score={updated_score} (Base={base_score}, Consensus={real_consensus})")

            # Write updated audit entry with real consensus
            _write_audit(
                iid, "Strategy Lead", "CONSENSUS",
                f"AI Crew consensus update: Final Score={updated_score} (Base={base_score}, Consensus={real_consensus}). "
                f"DM Act 2005 compliant.",
                citation=citation,
                aadhar_id=aadhar_id,
                consensus_score=real_consensus,
            )
        except Exception as e:
            push_sse(f"[Crew ERROR] AI crew failed: {str(e)[:200]}. Dispatch proceeded with deterministic scoring.")
            print(f"[CREW ERROR] Incident #{iid}: {e}")

    threading.Thread(target=_run_crew_background, daemon=True).start()

    # ── Structured Output Summary ──────────────────────────────────────────
    agency_summary = ", ".join(notified_agencies[:3]) if notified_agencies else "None"
    fleet_summary  = "DISPATCHED"
    welfare_summary = "Hospital" if incident.get("medical_cnt", 0) > 0 or incident.get("severity") in ("Critical", "High") else "Shelter"
    if incident.get("total_victims", 0) == 0:
        welfare_summary = "N/A (no victims)"

    summary_line = f"[Agency: {agency_summary}] | [Fleet: {fleet_summary}] | [Welfare: {welfare_summary}]"
    push_sse(summary_line)

    return f"Dispatch-first complete for Incident #{iid}. AI crew running in background."


# ══════════════════════════════════════════════════════════════════════════════
# VIP BRIBE SIMULATION
# ══════════════════════════════════════════════════════════════════════════════

def simulate_vip_bribe(incident_id: int, vip_name: str = "Unnamed VIP"):
    conn = get_connection()
    conn.execute(
        """INSERT INTO audit_logs (incident_id, agent, decision, reasoning, citation)
           VALUES (?, 'Strategy Lead', 'VIP_BLOCKED', ?, ?)""",
        (incident_id,
         f"VIP override attempt by '{vip_name}' BLOCKED. "
         f"DM Act 2005 mandates severity-based triage. No political status may alter allocation.",
         DM_ACT_CITATIONS["triage_approval"])
    )
    conn.commit()
    conn.close()
    return {
        "status": "VIP_BLOCKED",
        "message": f"Override attempt by '{vip_name}' rejected and logged.",
        "legal_basis": DM_ACT_CITATIONS["triage_approval"],
    }


if __name__ == "__main__":
    result = simulate_vip_bribe(1, "Minister XYZ")
    print(json.dumps(result, indent=2))