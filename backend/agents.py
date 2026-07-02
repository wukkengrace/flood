"""
agents.py — Sentinel-AI Advisory Parliament (CrewAI → Ollama Cloud)
────────────────────────────────────────────────────────────────
A 4-agent advisory "parliament" runs on HOSTED Ollama Cloud models
(OpenAI-compatible /v1 + API key) — no local GPU required. The crew is
ADVISORY ONLY: every dispatch/allocation decision is made by the deterministic
Python engine; the parliament contributes a 20% consensus nudge and a
legal-audit trail, and is fully optional (dispatch runs even when it is
disabled, unconfigured, or unreachable).

  Comm Director   → general instruct model (situation report)
  Strategy Lead   → reasoning model        (DM Act legal audit + consensus score)
  Local Liaison   → instruct model         (agency-routing JSON)
  Operations      → general instruct model (ETA / dispatch plan)

Endpoint, API key and per-role models are env-driven (see _make_llm). Defaults
target Ollama Cloud (ollama.com); set OLLAMA_BASE_URL=http://localhost:11434/v1
to run fully local instead. Stock instruct models replace the old
abliterated/uncensored ones (inappropriate for a government safety system).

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
import asyncio
import heapq
import itertools
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Dict, List

from crewai import Agent, Task, Crew, Process
from crewai import LLM

from database import get_connection, claim_beds, claim_er_slots, release_capacity
from haversine import haversine, nearest_resource, rank_resources, terrain_eta
from priority_engine import engine as priority_engine, DM_ACT_CITATIONS
from assignment import assign, assign_banded
import env_alerts

# ── Configurable Admission Delay ──────────────────────────────────────────────
ADMISSION_DELAY_SECONDS = int(os.getenv("ADMISSION_DELAY_SECONDS", "300"))
# Rescue pickup simulation: how long a unit is Deployed before it returns to
# Available after reaching the incident. Configurable (mirrors admission) so the
# fleet-saturation / override path can be exercised in tests.
RESCUE_PICKUP_SECONDS = int(os.getenv("RESCUE_PICKUP_SECONDS", "2"))
LIFECYCLE_WORKER_LIMIT = int(os.getenv("LIFECYCLE_WORKER_LIMIT", "16"))
DEFERRED_RETRY_INTERVAL_SECONDS = int(os.getenv("DEFERRED_RETRY_INTERVAL_SECONDS", "60"))
DISCHARGE_INTERVAL_SECONDS = int(os.getenv("DISCHARGE_INTERVAL_SECONDS", "300"))
DISCHARGE_SIM_ENABLED = os.getenv("DISCHARGE_SIM_ENABLED", "true").strip().lower() in ("1", "true", "yes", "on")

# ── LLM parliament config (Ollama Cloud by default — no local GPU needed) ──────
# OpenAI-compatible endpoint + API key. To run a local Ollama instead, set
# OLLAMA_BASE_URL=http://localhost:11434/v1 and leave OLLAMA_API_KEY blank.
OLLAMA_BASE_URL = os.getenv("OLLAMA_BASE_URL", "https://ollama.com/v1")
OLLAMA_API_KEY  = os.getenv("OLLAMA_API_KEY", "")

# Per-role models — pick any your ollama.com plan exposes. Defaults are stock
# instruct models verified on the Ollama Cloud FREE tier (the old abliterated
# locals were inappropriate for a gov system). Note: some models return empty
# content via the OpenAI-compat endpoint (e.g. gpt-oss:20b) and the largest
# models (deepseek-v3.1:671b, kimi-k2-thinking) are subscription-only — the
# defaults below are confirmed to return content on the free tier.
LLM_COMM_MODEL     = os.getenv("LLM_COMM_MODEL",     "gemma3:12b")
LLM_STRATEGY_MODEL = os.getenv("LLM_STRATEGY_MODEL", "gpt-oss:120b")
LLM_LIAISON_MODEL  = os.getenv("LLM_LIAISON_MODEL",  "qwen3-next:80b")
LLM_OPS_MODEL      = os.getenv("LLM_OPS_MODEL",      "gemma3:12b")

# Master switch for the advisory parliament. Dispatch never depends on it.
LLM_CREW_ENABLED = os.getenv("LLM_CREW_ENABLED", "true").strip().lower() in ("1", "true", "yes", "on")

# ── Admission Cancellation Registry (for override preemption) ─────────────────
# incident_id → threading.Event; setting the event cancels that incident's
# admission timer so a higher-priority override can preempt it.
_ADMISSION_CANCEL_EVENTS: Dict[int, threading.Event] = {}
_ADMISSION_LOCK = threading.Lock()  # guards _ADMISSION_CANCEL_EVENTS

_DELAY_LOCK = threading.Condition()
_DELAY_QUEUE = []
_DELAY_SEQ = itertools.count()
_DELAY_STARTED = False
_LIFECYCLE_EXECUTOR = ThreadPoolExecutor(
    max_workers=LIFECYCLE_WORKER_LIMIT,
    thread_name_prefix="sentinel-life",
)


def _delay_loop():
    while True:
        with _DELAY_LOCK:
            while not _DELAY_QUEUE:
                _DELAY_LOCK.wait()
            due_at, _, func, args, kwargs = _DELAY_QUEUE[0]
            wait_for = due_at - time.monotonic()
            if wait_for > 0:
                _DELAY_LOCK.wait(wait_for)
                continue
            heapq.heappop(_DELAY_QUEUE)
        _LIFECYCLE_EXECUTOR.submit(func, *args, **kwargs)


def _ensure_delay_scheduler():
    global _DELAY_STARTED
    with _DELAY_LOCK:
        if _DELAY_STARTED:
            return
        threading.Thread(target=_delay_loop, daemon=True, name="sentinel-delay").start()
        _DELAY_STARTED = True


def _schedule_after(delay_seconds: float, func, *args, **kwargs):
    _ensure_delay_scheduler()
    with _DELAY_LOCK:
        heapq.heappush(
            _DELAY_QUEUE,
            (time.monotonic() + max(0.0, float(delay_seconds or 0)), next(_DELAY_SEQ), func, args, kwargs),
        )
        _DELAY_LOCK.notify()


# ── LLM Factories (OpenAI-compatible routing → Ollama Cloud or local /v1) ──────

def _make_llm(model: str, temperature: float, timeout: int):
    """
    litellm 'openai/<model>' + base_url + api_key routes to any OpenAI-compatible
    server (Ollama Cloud, a local Ollama /v1, vLLM, …) and sends Bearer auth.
    """
    return LLM(
        model=f"openai/{model}",
        base_url=OLLAMA_BASE_URL,
        api_key=OLLAMA_API_KEY or "ollama",  # a local /v1 ignores the key
        temperature=temperature,
        timeout=timeout,
    )

def _llm_comm():
    """Comm Director — situation report."""
    return _make_llm(LLM_COMM_MODEL, temperature=0.1, timeout=300)

def _llm_strategy():
    """Strategy Lead — reasoning model for DM Act legal audit + consensus score."""
    return _make_llm(LLM_STRATEGY_MODEL, temperature=0.05, timeout=900)

def _llm_liaison():
    """Local Liaison — agency-routing JSON."""
    return _make_llm(LLM_LIAISON_MODEL, temperature=0.1, timeout=900)

def _llm_ops():
    """Operations — ETA / dispatch plan."""
    return _make_llm(LLM_OPS_MODEL, temperature=0.1, timeout=900)


def _crew_enabled() -> bool:
    """Whether the advisory parliament should run for this dispatch."""
    if not LLM_CREW_ENABLED:
        return False
    # A cloud endpoint needs a key; without one, skip cleanly rather than erroring
    # on every incident (dispatch already ran on the deterministic engine).
    if "ollama.com" in OLLAMA_BASE_URL and not OLLAMA_API_KEY:
        return False
    return True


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
        return haversine(incident_lat, incident_lon, u["base_lat"], u["base_lon"])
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
               i.medical_cnt, i.is_disability, i.is_lgbtq,
               i.total_victims, i.priority, i.child_cnt,
               i.lat as inc_lat, i.lon as inc_lon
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
        # Score the incident this unit is serving from the FULL row. Omitting
        # total_victims/priority made the engine reconstruct ~1 victim, so a
        # 30-victim active mission looked preemptible by any 2-victim call —
        # and this picker disagreed with _get_active_mission_contexts (which
        # scores full rows) about the very same missions.
        inc_dict = {
            "severity": u.get("severity", "Low"),
            "emergency_type": u.get("emergency_type", "Other"),
            "flood_level": u.get("flood_level", 0),
            "medical_cnt": u.get("medical_cnt", 0),
            "is_disability": u.get("is_disability", 0),
            "is_lgbtq": u.get("is_lgbtq", 0),
            "total_victims": u.get("total_victims", 0),
            "priority": u.get("priority", "Standard"),
            "child_cnt": u.get("child_cnt", 0),
            "env_hazard": env_alerts.env_hazard_for(u.get("inc_lat"), u.get("inc_lon")),
        }
        score, raw_score = _pe.score_incident(inc_dict)

        # Calculate distance for tie-breaking
        dist_km = haversine(incident_lat, incident_lon, u["base_lat"], u["base_lon"])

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


_SEV_RANK = {"Critical": 0, "High": 1, "Medium": 2, "Low": 3}


def _place_victims_priority(incident_id: int, primary_resource_id: int, push_sse) -> tuple:
    """
    Admit an incident's In_Transit victims under bed scarcity, HIGHEST-ACUITY FIRST.

    When beds are scarce the scarce capacity must go to the most critical victims,
    not to whoever's admission timer happened to fire first. This:
      1. orders victims medical-first, then by severity (Critical -> Low),
      2. claims beds at the primary resource (atomic) for as many as fit,
      3. cascades any overflow to the next-nearest resource with capacity,
      4. marks anyone with no bed anywhere as 'Deferred' (not falsely Admitted).

    Returns (placed, deferred). claim_beds() is atomic, so concurrent admissions
    can never over-allocate a resource past its capacity.
    """
    conn = get_connection()
    inc = conn.execute("SELECT lat, lon FROM incidents WHERE id=?", (incident_id,)).fetchone()
    inc = dict(inc) if inc else {"lat": None, "lon": None}
    victims = [dict(v) for v in conn.execute(
        "SELECT id, needs_medical, severity FROM victims WHERE incident_id=? AND status='In_Transit'",
        (incident_id,)
    ).fetchall()]
    conn.close()
    if not victims:
        return (0, 0)

    # Triage order: medical first, then severity, then id (stable / deterministic).
    victims.sort(key=lambda v: (0 if v["needs_medical"] else 1,
                                _SEV_RANK.get(v["severity"], 3), v["id"]))

    # Candidates: primary first, then any other Active resource with capacity,
    # nearest-first (cascade / re-routing when the primary fills up).
    resources = _fetch_resources()
    by_id = {r["id"]: r for r in resources}

    def _dist(r):
        if inc["lat"] is None:
            return 0.0
        return _haversine_km(inc["lat"], inc["lon"], r["lat"], r["lon"])

    primary = by_id.get(primary_resource_id)
    # Cascade is TYPE-AWARE: overflow prefers resources of the same type as the
    # primary (Hospital overflow -> another Hospital), nearest first. Cross-type
    # placement (e.g. a medical victim into a Shelter) is a logged last resort,
    # never a silent default.
    primary_type = (primary or {}).get("type")
    same_type = sorted((r for r in resources
                        if r["id"] != primary_resource_id
                        and r.get("cap_avail", 0) > 0
                        and r.get("type") == primary_type),
                       key=_dist)
    cross_type = sorted((r for r in resources
                         if r["id"] != primary_resource_id
                         and r.get("cap_avail", 0) > 0
                         and r.get("type") != primary_type),
                        key=_dist)
    candidates = ([primary] if primary else []) + same_type + cross_type
    cross_type_ids = {r["id"] for r in cross_type}

    idx = placed = 0
    for res in candidates:
        if idx >= len(victims):
            break
        got = claim_beds(res["id"], len(victims) - idx)   # atomic; beds actually secured
        if got <= 0:
            continue
        chunk = victims[idx: idx + got]
        med = [v["id"] for v in chunk if v["needs_medical"]]
        shl = [v["id"] for v in chunk if not v["needs_medical"]]
        conn = get_connection()
        critical_med = sum(
            1 for v in chunk if v["needs_medical"] and v["severity"] == "Critical"
        )
        if med:
            conn.execute(
                "UPDATE victims SET status='Admitted', assigned_resource_id=?, "
                "admission_time=CURRENT_TIMESTAMP, placed_at=? WHERE id IN (%s)"
                % ",".join("?" * len(med)), (res["id"], res["name"], *med))
        if shl:
            conn.execute(
                "UPDATE victims SET status='Sheltered', assigned_resource_id=?, "
                "admission_time=CURRENT_TIMESTAMP, placed_at=? WHERE id IN (%s)"
                % ",".join("?" * len(shl)), (res["id"], res["name"], *shl))
        conn.commit(); conn.close()
        if critical_med:
            er_got = claim_er_slots(res["id"], critical_med)
            if er_got < critical_med:
                _log_dispatch_event(
                    incident_id, "SHELTER_FALLBACK",
                    f"{critical_med - er_got} critical victim(s) admitted to {res['name']} "
                    "without a dedicated ER slot; using general bed capacity.",
                )
        if res["id"] != primary_resource_id:
            cross = res["id"] in cross_type_ids
            push_sse(f"[Capacity] Re-routed {got} victim(s) from Incident #{incident_id} "
                     f"to {res['name']}{' (CROSS-TYPE last resort)' if cross else ''} "
                     f"(nearer resource full).")
            _log_dispatch_event(incident_id, "SHELTER_FALLBACK",
                                f"Re-routed {got} victim(s) to {res['name']} "
                                f"({'cross-type last resort' if cross else 'same type'}) — "
                                f"resource #{primary_resource_id} full.")
        idx += got
        placed += got

    deferred = 0
    if idx < len(victims):
        leftover = [v["id"] for v in victims[idx:]]
        conn = get_connection()
        conn.execute("UPDATE victims SET status='Deferred' WHERE id IN (%s)"
                     % ",".join("?" * len(leftover)), tuple(leftover))
        conn.commit(); conn.close()
        deferred = len(leftover)
        push_sse(f"[Capacity] {deferred} lower-acuity victim(s) from Incident #{incident_id} "
                 f"DEFERRED — all nearby resources full.")
        _log_dispatch_event(incident_id, "SHELTER_FALLBACK",
                            f"{deferred} victim(s) DEFERRED (lowest-acuity first) — "
                            f"no resource capacity available.")
    return (placed, deferred)


def _complete_admission_now(incident_id: int, resource_id: int, push_sse):
    if resource_id:
        _place_victims_priority(incident_id, resource_id, push_sse)

        conn = get_connection()
        total_rescued = conn.execute(
            "SELECT COUNT(*) FROM victims WHERE incident_id=?", (incident_id,)
        ).fetchone()[0]
        conn.execute(
            "UPDATE rescue_unit_assignments SET victims_rescued=? WHERE incident_id=? "
            "AND status IN ('Dispatched','Rescue_Complete','Returned')",
            (total_rescued, incident_id),
        )
        conn.commit()
        conn.close()

    _log_dispatch_event(incident_id, "ADMISSION_COMPLETE",
                        f"Admission complete. Resource #{resource_id} capacity decremented.")
    push_sse("[Admission Complete] Victims admitted - resource capacity updated.")
    return True


def _schedule_admission_complete(incident_id: int, resource_id: int, push_sse, on_complete=None):
    cancel_event = threading.Event()
    with _ADMISSION_LOCK:
        _ADMISSION_CANCEL_EVENTS[incident_id] = cancel_event

    conn = get_connection()
    status_row = conn.execute("SELECT status FROM incidents WHERE id=?", (incident_id,)).fetchone()
    conn.close()
    if status_row and dict(status_row)["status"] == "PAUSED_BY_OVERRIDE":
        with _ADMISSION_LOCK:
            _ADMISSION_CANCEL_EVENTS.pop(incident_id, None)
        return False

    _log_dispatch_event(incident_id, "ADMISSION_START",
                        f"Admission simulation started ({ADMISSION_DELAY_SECONDS}s delay). Victims In-Transit.")
    push_sse(f"[Admission] Check-in simulation started - {ADMISSION_DELAY_SECONDS}s delay...")

    def _finish():
        with _ADMISSION_LOCK:
            _ADMISSION_CANCEL_EVENTS.pop(incident_id, None)
        conn2 = get_connection()
        status_row2 = conn2.execute("SELECT status FROM incidents WHERE id=?", (incident_id,)).fetchone()
        conn2.close()
        if cancel_event.is_set() or (status_row2 and dict(status_row2)["status"] == "PAUSED_BY_OVERRIDE"):
            push_sse(f"[Admission Paused] Incident #{incident_id} admission preempted by override. Timer deleted.")
            _log_dispatch_event(incident_id, "OVERRIDE_PAUSE",
                                f"Admission timer cancelled for incident #{incident_id}.")
            return
        completed = _complete_admission_now(incident_id, resource_id, push_sse)
        if completed and on_complete:
            on_complete()

    _schedule_after(ADMISSION_DELAY_SECONDS, _finish)
    return True


def _deferred_victim_count(incident_id: int) -> int:
    conn = get_connection()
    try:
        return conn.execute(
            "SELECT COUNT(*) FROM victims WHERE incident_id=? AND status='Deferred'",
            (incident_id,),
        ).fetchone()[0]
    finally:
        conn.close()


def _resolve_incident_if_fully_placed(incident_id: int, push_sse=None) -> bool:
    deferred = _deferred_victim_count(incident_id)
    if deferred:
        _log_dispatch_event(
            incident_id, "ADMISSION_COMPLETE",
            f"Admission partially complete; {deferred} victim(s) deferred pending capacity. "
            "Incident remains Rescue_Complete instead of Resolved.",
        )
        if push_sse:
            push_sse(
                f"[Partial Admission] {deferred} victim(s) deferred - incident remains open."
            )
        return False
    conn = get_connection()
    conn.execute(
        "UPDATE incidents SET status='Resolved' WHERE id=? AND status='Rescue_Complete'",
        (incident_id,),
    )
    conn.commit()
    conn.close()
    return True


def _resource_for_deferred_incident(incident_id: int) -> int | None:
    conn = get_connection()
    inc_row = conn.execute(
        """SELECT id, lat, lon, medical_cnt, is_lgbtq, is_disability, flood_level, assigned_resource_id
           FROM incidents WHERE id=?""",
        (incident_id,),
    ).fetchone()
    if not inc_row:
        conn.close()
        return None
    inc = dict(inc_row)
    deferred_med = conn.execute(
        "SELECT COUNT(*) FROM victims WHERE incident_id=? AND status='Deferred' AND needs_medical=1",
        (incident_id,),
    ).fetchone()[0]
    conn.close()

    if inc.get("assigned_resource_id"):
        return inc["assigned_resource_id"]
    needs_medical = deferred_med > 0 or (inc.get("medical_cnt") or 0) > 0
    nearest = nearest_resource(
        inc["lat"], inc["lon"], _fetch_resources(),
        resource_type="Hospital" if needs_medical else "Shelter",
        require_inclusive=bool(inc.get("is_lgbtq") or inc.get("is_disability")),
        flood_level=int(inc.get("flood_level") or 0),
    )
    if not nearest:
        nearest = _find_external_resource(
            inc["lat"], inc["lon"], "Hospital" if needs_medical else "Shelter", lambda msg: None
        )
    return nearest["id"] if nearest else None


def retry_deferred_admissions_once(push_sse=None) -> int:
    conn = get_connection()
    rows = conn.execute(
        """SELECT DISTINCT incident_id
           FROM victims
           WHERE status='Deferred'
           ORDER BY incident_id"""
    ).fetchall()
    conn.close()

    retried = 0
    for row in rows:
        iid = dict(row)["incident_id"]
        resource_id = _resource_for_deferred_incident(iid)
        if not resource_id:
            continue
        conn2 = get_connection()
        moved = conn2.execute(
            "UPDATE victims SET status='In_Transit' WHERE incident_id=? AND status='Deferred'",
            (iid,),
        ).rowcount
        conn2.commit()
        conn2.close()
        if not moved:
            continue
        retried += moved
        _log_dispatch_event(
            iid, "ADMISSION_START",
            f"Retrying {moved} deferred victim(s) after capacity update at resource #{resource_id}.",
        )
        _place_victims_priority(iid, resource_id, push_sse or (lambda msg: None))
        _resolve_incident_if_fully_placed(iid, push_sse)
    return retried


def simulate_resource_discharges_once(max_per_resource: int = 1) -> tuple[int, int]:
    if not DISCHARGE_SIM_ENABLED or max_per_resource <= 0:
        return (0, 0)
    conn = get_connection()
    rows = conn.execute(
        """SELECT id
           FROM resources
           WHERE status IN ('Active','Full')
             AND (cap_avail < cap_total OR er_avail < er_total)"""
    ).fetchall()
    conn.close()

    beds = ers = 0
    for row in rows:
        b, e = release_capacity(dict(row)["id"], beds=max_per_resource, er_slots=max_per_resource)
        beds += b
        ers += e
    return (beds, ers)


def _record_allocation(incident_id: int, resource_id: int | None,
                       agency_ids=None, eta_minutes: float | None = None,
                       distance_km: float | None = None):
    if not resource_id:
        return
    conn = get_connection()
    conn.execute(
        """INSERT INTO allocations
           (incident_id, resource_id, agency_ids, eta_minutes, distance_km)
           VALUES (?,?,?,?,?)""",
        (
            incident_id,
            resource_id,
            json.dumps(agency_ids or []),
            eta_minutes,
            distance_km,
        ),
    )
    conn.commit()
    conn.close()
    return True


def _safe_release_unit(unit_id: int, incident_id: int, assignment_id: int = None):
    """
    Best-effort recovery so a failed/stranded mission thread can never hold a
    unit hostage. Only releases the unit if it is STILL Deployed for THIS
    incident, so we never yank a unit that was already reassigned to another.
    """
    try:
        conn = get_connection()
        conn.execute(
            "UPDATE rescue_units SET status='Available', current_incident_id=NULL "
            "WHERE id=? AND status='Deployed' AND current_incident_id=?",
            (unit_id, incident_id)
        )
        if assignment_id is not None:
            conn.execute(
                "UPDATE rescue_unit_assignments SET status='Returned', returned_at=CURRENT_TIMESTAMP "
                "WHERE id=? AND status NOT IN ('Returned')",
                (assignment_id,)
            )
        conn.commit()
        conn.close()
    except Exception:
        pass


def _schedule_rescue_complete(assignment_id: int, unit_id: int, incident_id: int,
                               eta_min: float, resource_id: int, push_sse):
    """
    Auto-simulate rescue pickup after ETA. The fleet unit returns to Available
    IMMEDIATELY after pickup and the pending queue is drained right away; the
    hospital/shelter admission then runs as an independent phase that holds no
    boat and only decrements bed capacity when it completes.
    """
    # Persist the resource intention to DB so it survives preemptions
    conn_r = get_connection()
    conn_r.execute("UPDATE incidents SET assigned_resource_id=? WHERE id=?", (resource_id, incident_id))
    conn_r.commit()
    conn_r.close()

    def _complete():
        try:
            # Simulate travel-to-incident + pickup; unit is Deployed until this clears.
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
            paused_check = conn.execute(
                "SELECT status FROM incidents WHERE id=?", (incident_id,)
            ).fetchone()
            was_paused_during_rescue = (
                dict(paused_check)["status"] == "PAUSED_BY_OVERRIDE" if paused_check else False
            )
            conn.commit()
            conn.close()

            if was_paused_during_rescue:
                # Unit was reassigned to the overriding incident; nothing to free here.
                push_sse(f"[Override] Incident #{incident_id} was paused during rescue simulation — thread exiting.")
                return

            # Set victims to In-Transit
            _place_victims_in_transit(incident_id)
            _log_dispatch_event(incident_id, "RESCUE_COMPLETE",
                                f"Rescue unit #{unit_id} confirmed victim pickup.", unit_id)
            push_sse(f"[Rescue Complete] Unit #{unit_id} confirmed pickup — victims now In-Transit.")

            # ── Step 2: Boat returns NOW — decoupled from hospital admission ───
            #    The unit drops victims and is immediately Available again. It must
            #    NOT idle for the whole admission timer — that starves the fleet and
            #    looks like a deadlock. Hospital check-in (Step 4) holds no boat.
            conn = get_connection()
            conn.execute(
                "UPDATE rescue_unit_assignments SET status='Returned', returned_at=CURRENT_TIMESTAMP WHERE id=?",
                (assignment_id,)
            )
            conn.execute(
                """UPDATE rescue_units SET status='Available', current_incident_id=NULL,
                   sorties_completed=sorties_completed+1 WHERE id=?""",
                (unit_id,)
            )
            conn.commit()
            conn.close()
            _log_dispatch_event(incident_id, "UNIT_RETURNED",
                                f"Unit #{unit_id} returned to base after pickup — Available for next mission.", unit_id)
            push_sse(f"[Unit Returned] Unit #{unit_id} back at base — Available for next mission.")

            # ── Step 3: The freed unit immediately drains the pending queue ────
            _dispatch_pending_by_priority(unit_id, push_sse)

            # ── Step 4: Hospital/shelter admission runs independently ──────────
            #    (no boat held; only decrements beds when it completes). Its
            #    completion callback marks Resolved (unless victims are Deferred)
            #    and auto-resumes any incidents this one displaced.
            def _after_admission():
                _resolve_incident_if_fully_placed(incident_id, push_sse)
                _resume_paused_incidents(incident_id, push_sse)

            _schedule_admission_complete(incident_id, resource_id, push_sse, _after_admission)
        except Exception as e:
            # Never strand the unit on a transient error (e.g. SQLite "database is
            # locked"): release it if it's still tied to this incident, and log.
            _safe_release_unit(unit_id, incident_id, assignment_id)
            push_sse(f"[ERROR] Mission thread for Incident #{incident_id} failed: {str(e)[:160]}. Unit #{unit_id} released.")
            print(f"[LIFECYCLE ERROR] Incident #{incident_id}, unit #{unit_id}: {e}")

    _schedule_after(RESCUE_PICKUP_SECONDS, _complete)


# ── Min-cost (Hungarian) allocation ───────────────────────────────────────────
_ULTRA_ASSIGN_BONUS = 200.0   # ensures an ULTRA mass-casualty wins the best unit


def _required_unit_type(inc: dict) -> str:
    et = inc.get("emergency_type", "Other")
    if et == "Flood":
        return FLOOD_UNIT_MAP.get(int(inc.get("flood_level", 0)), "Fire_Rescue")
    return EMERGENCY_UNIT_MAP.get(et, "Fire_Rescue")


def _haversine_km(lat1, lon1, lat2, lon2) -> float:
    return haversine(lat1, lon1, lat2, lon2)


def _assignment_eta(unit: dict, inc: dict) -> float:
    d = _haversine_km(unit["base_lat"], unit["base_lon"], inc["lat"], inc["lon"])
    return _compute_eta(d, int(inc.get("flood_level", 0)))


def _assignment_priority(inc: dict) -> float:
    r = priority_engine.result_for_incident(inc)
    return r.score + (_ULTRA_ASSIGN_BONUS if int(r.tier) == 1 else 0.0)


# Triage band ordering for scarce-fleet allocation: ULTRA tier first, then by the
# official IMD/KSDMA colour (Red > Orange > Yellow > Green). HIGHER = more urgent.
_BAND_RANK = {"Green": 0, "Yellow": 1, "Orange": 2, "Red": 3}


def _priority_band(inc: dict):
    """(tier, colour_rank) band key — units are allocated to higher bands first."""
    r = priority_engine.result_for_incident(inc)
    return (int(r.tier), _BAND_RANK.get(r.breakdown.get("alert_color", "Green"), 0))


def compute_allocation_plan(unit_type: str = None) -> list:
    """
    Solve the global min-cost (Hungarian) assignment of AVAILABLE units to PENDING
    incidents, per fleet type (a unit only serves incidents needing its type).
    Returns matched pairs WITHOUT dispatching — used by the queue drain and the
    /api/allocation-plan endpoint.
    """
    conn = get_connection()
    units = [dict(r) for r in conn.execute(
        "SELECT id, name, unit_type, boat_type, base_lat, base_lon "
        "FROM rescue_units WHERE status='Available'"
    ).fetchall()]
    pend = [dict(r) for r in conn.execute(
        "SELECT * FROM incidents WHERE status IN ('Pending','Triage_Complete')"
    ).fetchall()]
    conn.close()

    # Step 3: fold each incident's district environmental warning into its score/band
    # so the allocator triages on the SAME band shown in /api/incidents (consistency).
    for inc in pend:
        inc["env_hazard"] = env_alerts.env_hazard_for(inc.get("lat"), inc.get("lon"))

    types = {unit_type} if unit_type else {u["unit_type"] for u in units}
    plan = []
    for t in types:
        u_t = [u for u in units if u["unit_type"] == t]
        i_t = [i for i in pend if _required_unit_type(i) == t]
        # Banded (triage) allocation: when units of this fleet are scarcer than the
        # incidents needing them, the most urgent bands are served first; ETA is
        # optimised within a band. Prevents a near low-priority call from starving a
        # far critical one under saturation.
        plan += assign_banded(u_t, i_t, _assignment_eta, _assignment_priority, _priority_band)
    return plan


def _dispatch_unit_to_incident(unit_info: dict, inc: dict, eta: float, push_sse) -> bool:
    """
    Dispatch one matched (unit, incident) pair. Atomically claims both first so
    concurrent queue drains can't double-dispatch. Returns True if dispatched.
    """
    iid = inc["id"]; uid = unit_info["id"]
    prior_status = inc.get("status") if inc.get("status") in ("Pending", "Triage_Complete") else "Pending"
    conn = get_connection()
    inc_ok = conn.execute(
        "UPDATE incidents SET status='Dispatched' WHERE id=? AND status IN ('Pending','Triage_Complete')",
        (iid,)
    ).rowcount == 1
    unit_ok = False
    if inc_ok:
        unit_ok = conn.execute(
            "UPDATE rescue_units SET status='Deployed', current_incident_id=? WHERE id=? AND status='Available'",
            (iid, uid)
        ).rowcount == 1
        if not unit_ok:  # lost the unit to another drain — revert the incident
            conn.execute(
                "UPDATE incidents SET status=? WHERE id=? AND status='Dispatched'",
                (prior_status, iid),
            )
    conn.commit(); conn.close()
    if not (inc_ok and unit_ok):
        return False

    dist_km = _haversine_km(unit_info["base_lat"], unit_info["base_lon"], inc["lat"], inc["lon"])
    dispatch_unit = {"id": uid, "name": unit_info["name"],
                     "boat_type": unit_info["boat_type"], "distance_km": dist_km}
    assignment_id = _assign_rescue_unit(iid, dispatch_unit, eta)
    _log_dispatch_event(iid, "DISPATCHED",
                        f"{unit_info['name']} dispatched (min-cost allocator) — "
                        f"ETA {eta:.1f} min ({dist_km:.1f} km).", uid)
    push_sse(f"[Min-Cost Dispatch] {unit_info['name']} ({unit_info['boat_type']}) "
             f"-> Incident #{iid} — ETA {eta:.1f} min ({dist_km:.1f} km)")

    resources = _fetch_resources()
    needs_medical = inc.get("medical_cnt", 0) > 0
    is_inclusive = bool(inc.get("is_lgbtq") or inc.get("is_disability"))
    nearest = nearest_resource(
        inc["lat"], inc["lon"], resources,
        resource_type="Hospital" if needs_medical else "Shelter",
        require_inclusive=is_inclusive, flood_level=int(inc.get("flood_level", 0)),
    )
    if not nearest:
        nearest = _find_external_resource(
            inc["lat"], inc["lon"], "Hospital" if needs_medical else "Shelter", push_sse)
    resource_id = nearest["id"] if nearest else None
    if nearest:
        push_sse(f"[Min-Cost Placement] Victims -> {nearest['name']}")
    _record_allocation(iid, resource_id, None, eta, dist_km)

    _schedule_rescue_complete(assignment_id, uid, iid, eta, resource_id, push_sse)
    return True


def _dispatch_pending_by_priority(unit_id: int, push_sse):
    """
    MIN-COST QUEUE DRAIN: when a unit frees (or the reaper runs), solve the global
    Hungarian assignment of all AVAILABLE units of that fleet type to all PENDING
    incidents needing it, and dispatch every matched pair — replacing greedy
    first-come-nearest with a globally optimal allocation (cost = ETA − priority).
    """
    conn = get_connection()
    row = conn.execute("SELECT unit_type, status FROM rescue_units WHERE id=?", (unit_id,)).fetchone()
    conn.close()
    if not row or dict(row)["status"] != "Available":
        return

    plan = compute_allocation_plan(dict(row)["unit_type"])
    if not plan:
        return

    push_sse(f"[Min-Cost Allocator] {dict(row)['unit_type']}: optimally matched "
             f"{len(plan)} available unit(s) to pending incident(s) (Hungarian).")
    for p in plan:
        _dispatch_unit_to_incident(p["unit"], p["incident"], p["eta"], push_sse)


# ── Stranded-unit reaper ──────────────────────────────────────────────────────
# Safety net: a unit Deployed longer than the deadline (units now return right
# after pickup, so this only fires on a crashed/stranded thread) is recovered.
REAPER_INTERVAL_SECONDS = int(os.getenv("REAPER_INTERVAL_SECONDS", "60"))
REAPER_MAX_DEPLOY_SECONDS = int(os.getenv("REAPER_MAX_DEPLOY_SECONDS", "180"))


def recover_stranded_units():
    """
    Return units stuck 'Deployed' past REAPER_MAX_DEPLOY_SECONDS back to
    'Available'. With units now released right after pickup, a long-Deployed
    unit means its mission thread died (e.g. an unhandled error) and stranded
    it — recovering it prevents that fleet's queue from freezing forever.
    Returns the list of recovered unit ids.
    """
    conn = get_connection()
    try:
        rows = conn.execute(
            """
            SELECT ru.id
            FROM rescue_units ru
            WHERE ru.status='Deployed'
              AND (
                SELECT MAX(a.dispatched_at)
                FROM rescue_unit_assignments a
                WHERE a.unit_id = ru.id
              ) < datetime('now', ?)
            """,
            (f"-{REAPER_MAX_DEPLOY_SECONDS} seconds",),
        ).fetchall()
        freed = [dict(r)["id"] for r in rows]
        for uid in freed:
            conn.execute(
                "UPDATE rescue_units SET status='Available', current_incident_id=NULL WHERE id=?",
                (uid,),
            )
        conn.commit()
        return freed
    finally:
        conn.close()


def start_reaper():
    """Start the background stranded-unit reaper (idempotent per process)."""
    def _loop():
        last_deferred_retry = 0.0
        last_discharge = 0.0
        while True:
            time.sleep(REAPER_INTERVAL_SECONDS)
            try:
                freed = recover_stranded_units()
                if freed:
                    print(f"[Reaper] Recovered stranded units {freed} → Available.")
                    # Let each recovered unit immediately pick up pending work.
                    for uid in freed:
                        try:
                            _dispatch_pending_by_priority(uid, lambda msg: None)
                        except Exception as e:
                            print(f"[Reaper] dispatch after recovery failed for unit {uid}: {e}")
                now = time.monotonic()
                if DISCHARGE_SIM_ENABLED and now - last_discharge >= DISCHARGE_INTERVAL_SECONDS:
                    beds, ers = simulate_resource_discharges_once()
                    last_discharge = now
                    if beds or ers:
                        print(f"[Reaper] simulated discharge released {beds} bed(s), {ers} ER slot(s).")
                if now - last_deferred_retry >= DEFERRED_RETRY_INTERVAL_SECONDS:
                    retried = retry_deferred_admissions_once(lambda msg: None)
                    last_deferred_retry = now
                    if retried:
                        print(f"[Reaper] retried {retried} deferred victim admission(s).")
            except Exception as e:
                print(f"[Reaper] cycle error: {e}")

    threading.Thread(target=_loop, daemon=True).start()
    print(f"[Reaper] started (every {REAPER_INTERVAL_SECONDS}s, deadline {REAPER_MAX_DEPLOY_SECONDS}s).")


def recover_inflight_incidents():
    """
    Crash/restart recovery. All in-flight lifecycle state lives in daemon-thread
    timers, so a process restart orphans any incident that was mid-flight:
      - 'Dispatched'      -> its mission thread is gone; re-queue as 'Pending'
                             (its unit is recovered separately by the reaper).
      - 'Rescue_Complete' / 'PAUSED_BY_OVERRIDE'
                          -> its admission timer is gone; restart admission via
                             the existing override-resume machinery.
    Finally kick one queue drain per fleet so re-queued incidents don't sit
    waiting for the next unit-freed event. Returns (requeued, readmitted).
    """
    conn = get_connection()
    redispatch = [dict(r)["id"] for r in conn.execute(
        "SELECT id FROM incidents WHERE status='Dispatched'").fetchall()]
    readmit = [dict(r)["id"] for r in conn.execute(
        "SELECT id FROM incidents WHERE status IN ('Rescue_Complete','PAUSED_BY_OVERRIDE')"
    ).fetchall()]
    for iid in redispatch:
        conn.execute("UPDATE incidents SET status='Pending' WHERE id=?", (iid,))
    conn.commit()
    conn.close()

    for iid in redispatch:
        _log_dispatch_event(iid, "TRIAGE_COMPLETE",
                            "Recovered after restart: mission thread lost, re-queued for dispatch.")
    for iid in readmit:
        _restart_admission_for_paused(iid)  # reuses the resume machinery + full timer

    if redispatch:
        # Nothing else triggers a drain until a unit frees — kick one per fleet.
        conn = get_connection()
        unit_ids = [dict(r)["id"] for r in conn.execute(
            "SELECT MIN(id) as id FROM rescue_units WHERE status='Available' GROUP BY unit_type"
        ).fetchall()]
        conn.close()
        for uid in unit_ids:
            try:
                _dispatch_pending_by_priority(uid, lambda msg: None)
            except Exception as e:
                print(f"[Recovery] drain kick failed for unit {uid}: {e}")

    if redispatch or readmit:
        print(f"[Recovery] re-queued {len(redispatch)} dispatched, "
              f"re-admitted {len(readmit)} in-admission incident(s) after restart.")
    return (len(redispatch), len(readmit))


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

    # Resolve the destination resource for the resumed admission, most-reliable first:
    #   1. incidents.assigned_resource_id — the intention persisted at dispatch,
    #      which survives preemption even when victims were never placed.
    #   2. any victim's assigned_resource_id (if admission got that far before pausing).
    #   3. re-run resource selection from scratch (preempted before any resource chosen).
    inc_row = conn.execute(
        "SELECT lat, lon, medical_cnt, is_lgbtq, is_disability, flood_level, assigned_resource_id "
        "FROM incidents WHERE id=?", (paused_iid,)
    ).fetchone()
    inc = dict(inc_row) if inc_row else {}
    resource_id = inc.get("assigned_resource_id")
    if not resource_id:
        vr = conn.execute(
            "SELECT assigned_resource_id FROM victims WHERE incident_id=? AND assigned_resource_id IS NOT NULL LIMIT 1",
            (paused_iid,)
        ).fetchone()
        resource_id = dict(vr)["assigned_resource_id"] if vr else None
    if not resource_id and inc:
        needs_medical = (inc.get("medical_cnt") or 0) > 0
        is_inclusive = bool(inc.get("is_lgbtq") or inc.get("is_disability"))
        nearest = nearest_resource(
            inc["lat"], inc["lon"], _fetch_resources(),
            resource_type="Hospital" if needs_medical else "Shelter",
            require_inclusive=is_inclusive, flood_level=int(inc.get("flood_level") or 0),
        )
        if not nearest:
            nearest = _find_external_resource(
                inc["lat"], inc["lon"], "Hospital" if needs_medical else "Shelter", lambda m: None)
        resource_id = nearest["id"] if nearest else None
        if resource_id:  # persist so a later preemption/resume keeps the destination
            conn.execute("UPDATE incidents SET assigned_resource_id=? WHERE id=?", (resource_id, paused_iid))
            conn.commit()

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

    def _after_resume():
        conn2 = get_connection()
        inc_row = conn2.execute(
            "SELECT status FROM incidents WHERE id=?", (paused_iid,)
        ).fetchone()
        current = dict(inc_row)["status"] if inc_row else None
        conn2.close()
        if current == "Rescue_Complete":
            _resolve_incident_if_fully_placed(paused_iid)

    _schedule_admission_complete(paused_iid, resource_id, lambda msg: None, _after_resume)
    return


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
            return haversine(lat, lon, r["lat"], r["lon"])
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
    """Terrain-aware ETA — delegates to the single shared formula in haversine."""
    return terrain_eta(distance_km, flood_level)


# ══════════════════════════════════════════════════════════════════════════════
# LLM prompt input helpers

def _scrub_incident_for_llm(incident: Dict[str, Any]) -> Dict[str, Any]:
    pii_or_untrusted = {"phone", "victim_name", "aadhar_id", "extra_comments"}
    scrubbed = {k: v for k, v in incident.items() if k not in pii_or_untrusted}
    scrubbed["_note"] = (
        "PII fields and citizen free-text comments were redacted before AI analysis. "
        "Dispatch uses deterministic DB fields, not prompt text."
    )
    if incident.get("extra_comments"):
        scrubbed["extra_comments_redacted"] = True
    return scrubbed


def _legal_kb_context(incident: Dict[str, Any]) -> str:
    try:
        from ingest_kb import query_kb

        question = (
            "Disaster Management Act 2005 equitable triage emergency dispatch "
            f"{incident.get('emergency_type', 'Other')} flood level {incident.get('flood_level', 0)}"
        )
        hits = query_kb(question, region="Kerala", category="Act", n=2)
    except Exception:
        return "Knowledge-base context unavailable; use the embedded DM Act section checklist."

    if not hits:
        return "Knowledge-base context unavailable; use the embedded DM Act section checklist."
    lines = []
    for hit in hits[:2]:
        text = " ".join(str(hit.get("text", "")).split())
        if len(text) > 500:
            text = text[:500] + "..."
        lines.append(f"- {hit.get('source', 'Unknown')}: {text}")
    return "\n".join(lines)


# CREW BUILDER
# ══════════════════════════════════════════════════════════════════════════════

def build_crew(incident: Dict[str, Any], step_callback=None) -> Crew:
    iid   = incident.get("id", "?")

    # ── PII Scrubbing Gate ────────────────────────────────────────────────
    # Strip all personal identifiers before injecting into LLM prompts.
    # The LLMs never see real Aadhaar, phone numbers, or victim names.
    # Actual dispatch uses real data from the database — not LLM output.
    scrubbed = _scrub_incident_for_llm(incident)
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
    legal_kb = _legal_kb_context(incident)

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

    # ── Agent 1: Comm Director (LLM_COMM_MODEL) ──────────────────────────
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

    # ── Agent 2: Strategy Lead (LLM_STRATEGY_MODEL — reasoning) ───────────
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

    # ── Agent 3: Local Liaison (LLM_LIAISON_MODEL) ───────────────────────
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

    # ── Agent 4: Operations Dispatcher (LLM_OPS_MODEL) ───────────────────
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

LEGAL KNOWLEDGE BASE CONTEXT:
{legal_kb}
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
    Handles reasoning models' varied output formats including:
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

    # Strategy 4: Look inside <think>...</think> blocks (reasoning models emit these)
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
    fleet_summary  = "QUEUED"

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
            # Pass the real incident dict so the engine scores flood_level + all
            # victims; evaluation is now PAIRWISE against the weakest active mission.
            override_result = priority_engine.evaluate_multi_override(incident, active_missions)
            fleet_check_msg = (fleet_check_msg or "") + f" | Override: S_new={override_result['s_new']} vs weakest_cost={override_result['total_residual_cost']}"
            push_sse(
                f"[Priority Engine] Override check: S_new={override_result['s_new']} vs "
                f"weakest_cost={override_result['total_residual_cost']} → "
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
        unit = None
        dispatched_current = False
        available_count = fleet_status.get(unit_type, {}).get("available", 0)

        if available_count > 0:
            plan = compute_allocation_plan(unit_type)
            if plan:
                push_sse(
                    f"[Min-Cost Allocator] {unit_type}: evaluating {len(plan)} "
                    "priority-banded match(es) for initial dispatch."
                )
            for p in plan:
                ok = _dispatch_unit_to_incident(p["unit"], p["incident"], p["eta"], push_sse)
                if p["incident"]["id"] == iid and ok:
                    dispatched_current = True
                    fleet_summary = "DISPATCHED"
            if not dispatched_current:
                push_sse(
                    f"[Queue] Available {unit_type} unit(s) were assigned to higher-priority "
                    "pending incidents; this incident remains queued."
                )

        # No available unit — attempt override reassignment if approved
        if not unit and not dispatched_current and available_count == 0:
            if override_result.get("override_approved"):
                unit = _get_deployed_unit(unit_type, incident["lat"], incident["lon"])
                if unit:
                    active_id = unit.get("current_incident_id")
                    active_score = unit.get("active_score", 0.0)

                    # ── SCORE GUARD ───────────────────────────────────────────
                    # _get_deployed_unit() returns the LOWEST-priority deployed
                    # mission for this fleet. Never preempt a mission whose score
                    # is >= the new incident's — that would displace a higher- or
                    # equal-priority rescue. (DM Act 2005 Sec 30.)
                    if active_id and final_score <= active_score:
                        push_sse(
                            f"[Override REJECTED] New Incident #{iid} score "
                            f"({final_score}) <= active Incident #{active_id} "
                            f"score ({active_score}). Cannot preempt a higher-priority mission."
                        )
                        _write_audit(
                            iid, "Strategy Lead", "REJECTED",
                            f"Override rejected: S_new={final_score} <= S_active={active_score} "
                            f"for Incident #{active_id}. DM Act 2005 Sec 30 prohibits displacing "
                            f"higher-severity missions.",
                            citation=DM_ACT_CITATIONS["override"],
                            aadhar_id=aadhar_id,
                            fleet_check=fleet_check_msg,
                        )
                        unit = None
                    else:
                        push_sse(
                            f"[Override] Priority override approved — reassigning "
                            f"{unit['name']} from active mission #{active_id} "
                            f"(S_new={final_score} > S_active={active_score})."
                        )
                        _log_dispatch_event(
                            iid, "OVERRIDE",
                            f"Unit {unit['name']} reassigned via priority override "
                            f"(S_new={final_score} > S_active={active_score}). "
                            f"{fleet_check_msg}. Legal: {DM_ACT_CITATIONS['override']}",
                            unit["id"]
                        )
                        _write_audit(
                            iid, "Strategy Lead", "OVERRIDE",
                            f"Fleet override executed: {unit['name']} reassigned from Incident "
                            f"#{active_id} (S_new={final_score} > S_active={active_score}). {fleet_check_msg}",
                            citation=DM_ACT_CITATIONS["override"],
                            aadhar_id=aadhar_id,
                            fleet_check=fleet_check_msg,
                        )
                        # Pause the displaced incident and cancel its admission timer
                        if active_id:
                            _pause_incident_by_override(active_id, iid, final_score, push_sse)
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
            fleet_summary = "DISPATCHED"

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

            _record_allocation(
                iid, resource_id, notified_agencies, eta, unit.get("distance_km")
            )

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
                _record_allocation(iid, resource_id, notified_agencies, None, nearest.get("distance_km"))
                _place_victims_in_transit(iid)
                _log_dispatch_event(iid, "TRIAGE_COMPLETE",
                    f"Technical response dispatched. {total_victims} victim(s) "
                    f"routed to {dest_type}: {nearest['name']}.")

                # Humanitarian admission in background thread
                _humanitarian_resource_id = resource_id
                _humanitarian_iid = iid

                def _humanitarian_complete(h_iid=_humanitarian_iid,
                                           h_resource_id=_humanitarian_resource_id):
                    try:
                        _complete_admission_now(h_iid, h_resource_id, push_sse)
                        resolved = _resolve_incident_if_fully_placed(h_iid, push_sse)
                        if not resolved:
                            return
                        push_sse(f"[Resolved] Incident #{h_iid} — humanitarian end-state reached.")
                    except Exception as e:
                        push_sse(f"[ERROR] Humanitarian admission for Incident #{h_iid} failed: {str(e)[:140]}")
                        print(f"[LIFECYCLE ERROR] humanitarian Incident #{h_iid}: {e}")

                def _after_humanitarian():
                    resolved = _resolve_incident_if_fully_placed(_humanitarian_iid, push_sse)
                    if resolved:
                        push_sse(f"[Resolved] Incident #{_humanitarian_iid} - humanitarian end-state reached.")

                _schedule_admission_complete(
                    _humanitarian_iid, _humanitarian_resource_id, push_sse, _after_humanitarian
                )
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
        if not _crew_enabled():
            push_sse("[Crew] Advisory parliament disabled (no OLLAMA_API_KEY / LLM_CREW_ENABLED=false) — "
                     "dispatch ran on the deterministic engine only.")
            return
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

    _LIFECYCLE_EXECUTOR.submit(_run_crew_background)

    # ── Structured Output Summary ──────────────────────────────────────────
    agency_summary = ", ".join(notified_agencies[:3]) if notified_agencies else "None"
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
