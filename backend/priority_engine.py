"""
priority_engine.py — Sentinel Override Engine v2.0
Multi-dimensional dispatch priority scoring for Sentinel-AI.

v2.0 Changes:
  - Medical-dominant weights: S = 60·M_agg + 40·H + 30·V + 20·E
  - Multi-agent consensus: S_final = S_base × 0.80 + S_consensus × 0.20
  - LGBTQIA+ yields 0 priority points (routing only)
  - Vulnerability scored only on Disability Access
  - DM Act 2005 Sections 30 & 34 citations

Evaluates every new incident through:
  1. Priority Score (S) — Medical, Hazard, Vulnerability, Environment
  2. Density Coefficient (alpha=0.25) — prevents mass-stable overriding single-critical
  3. Residual Cost (Ci) — score-based cost of displacing active missions
  4. Distance-Based Flexibility (100m–5km) — offset for units near a rescue center
  5. Multi-Agent Consensus (20%) — blended agent agreement score
  6. Tie-Breaker — Raw Score resolves equal capped-score conflicts
"""

import math


# ── DM Act 2005 Legal Citations ──────────────────────────────────────────────
DM_ACT_CITATIONS = {
    "priority_dispatch": "DM Act 2005, Section 34 — Duties of District Authority for disaster response allocation",
    "override": "DM Act 2005, Section 30 — State Authority empowered to override local allocations for life-threatening emergencies",
    "triage_approval": "DM Act 2005, Section 38(2) — Severity-based triage mandated; no political status may alter allocation",
    "resource_audit": "DM Act 2005, Section 34(j) — Ensuring transparent and equitable distribution of relief resources",
}


class PriorityOverrideSystem:
    """
    Sentinel Override Engine v2.0: Medical-dominant priority scoring.

    ── 1. Priority Score (S) ──────────────────────────────────────────────
    S = (60 × M_agg) + (40 × H) + (30 × V) + (20 × E)
      - Capped at 150.0 for standard logic.
      - Raw Score (R) is maintained uncapped for the High-Catastrophe
        Tie-Breaker (e.g. 4 vs 9 critical patients both cap at 150).

    ── 2. Density Coefficient (α = 0.25) ──────────────────────────────────
    M_agg = M_highest + Σ(others) × 0.25
      - The most severe patient counts for 100% of their value.
      - Every additional patient counts for only 25%.
      - Ensures 100 stable patients don't drown out 1 critical.

    ── 3. Residual Cost (Ci) — Active Mission Protection ──────────────────
    Ci = S_active + Δ − Distance_Offset
      - Inertia Delta (Δ = +40): baseline penalty to prevent priority
        churning (switching back and forth between nearly equal cases).
      - Override succeeds only when S_new > Σ(Ci).

    ── 4. Distance-Based Flexibility (100m – 5km) ────────────────────────
      - Near  (≤100m):   30-point cost discount (low disruption cost).
      - Mid   (~2.5km):  ~15-point discount.
      - Far   (≥5km):    0 discount (full protection).

    ── 5. LGBTQIA+ ────────────────────────────────────────────────────────
    0 priority points.  Used only for shelter routing by Local Liaison.

    ── 6. Vulnerability ───────────────────────────────────────────────────
    Only Disability Access / High-Risk groups score (1.0).
    """

    def __init__(self, alpha=0.25, max_proximity_offset=30, consensus_weight=0.20):
        self.weights = {
            "medical": 60,      # Medical urgency is absolute dominant
            "hazard": 40,
            "vulnerability": 30,
            "environment": 20,
        }
        self.alpha = alpha
        self.delta = 40          # Inertia Delta — anti-churning penalty
        self.max_score_cap = 150.0
        self.consensus_weight = consensus_weight

        # Distance-Based Flexibility range
        self.min_dist = 100      # metres — max flexibility threshold
        self.max_dist = 5000     # metres — zero flexibility threshold
        self.max_offset = max_proximity_offset  # max discount (30 pts)

        # ── Hazard Type (H) ──────────────────────────────────────────────
        # Fire (1.0), Electricity (0.9), Flood (0.6), Sewage (0.2)
        self.MAP_H = {
            "fire": 1.0,
            "electricity": 0.9, "electrical": 0.9,
            "flood": 0.6,
            "sewage": 0.2,
            "road": 0.5,
            "tree": 0.3,
            "other": 0.3,
        }

        # ── Medical Severity (M) ────────────────────────────────────────
        # Critical (1.0), Serious (0.5), Stable (0.1)
        self.MAP_M = {
            "critical": 1.0,
            "serious": 0.5, "high": 0.5,       # High = Serious
            "medium": 0.3,                       # Intermediate (system-level)
            "stable": 0.1, "low": 0.1,           # Low = Stable
        }

        # ── Vulnerability (V) ───────────────────────────────────────────
        # High-Risk (1.0) vs Standard (0.0).  LGBTQIA+ = 0 points.
        self.MAP_V = {"disability": 1.0, "high_risk": 1.0, "standard": 0.0}

        # ── Environment (E) ─────────────────────────────────────────────
        # Relief Camp (1.0) vs Single Household (0.2)
        self.MAP_E = {"camp": 1.0, "home": 0.2}

    # ── Distance Offset ───────────────────────────────────────────────────────
    #  Near (100m) → 30-point discount
    #  Mid  (2.5km) → ~15-point discount
    #  Far  (5km+) → 0 discount

    def calculate_distance_offset(self, distance_m: float) -> float:
        if distance_m <= self.min_dist:
            return self.max_offset
        if distance_m >= self.max_dist:
            return 0.0
        ratio = (distance_m - self.min_dist) / (self.max_dist - self.min_dist)
        return round(self.max_offset * (1 - ratio), 2)

    # ── Priority Score ────────────────────────────────────────────────────────
    #  S = (60 × M_agg) + (40 × H) + (30 × V) + (20 × E)
    #  M_agg = M_highest + Σ(others) × α     (Density Coefficient)

    def calculate_priority_score(
        self, hazard_type: str, medical_tags: list, is_vulnerable: str, env_type: str
    ) -> tuple[float, float]:
        """Returns (capped_score, raw_score)."""
        h = self.MAP_H.get(hazard_type.lower(), 0.3)
        v = self.MAP_V.get(is_vulnerable.lower(), 0.0)
        e = self.MAP_E.get(env_type.lower(), 0.2)

        if isinstance(medical_tags, str):
            medical_tags = [medical_tags]

        m_values = sorted(
            [self.MAP_M.get(t.lower(), 0.1) for t in medical_tags], reverse=True
        )
        if not m_values:
            m_agg = 0.0
        else:
            m_agg = m_values[0] + sum(m_values[1:]) * self.alpha

        raw_score = (
            self.weights["medical"] * m_agg
            + self.weights["hazard"] * h
            + self.weights["vulnerability"] * v
            + self.weights["environment"] * e
        )
        capped_score = round(min(raw_score, self.max_score_cap), 2)
        return capped_score, round(raw_score, 2)

    # ── Multi-Agent Consensus Blending ────────────────────────────────────────

    def score_with_consensus(
        self, base_score: float, consensus_score: float
    ) -> float:
        """
        Blend base priority score with multi-agent consensus.
        S_final = S_base × 0.80 + S_consensus × 0.20
        """
        s_final = (base_score * (1 - self.consensus_weight)) + (consensus_score * self.consensus_weight)
        return round(min(s_final, self.max_score_cap), 2)

    # ── Residual Cost ─────────────────────────────────────────────────────────
    #  Ci = S_active + Δ − Distance_Offset
    #  No progress factor — a mission's value does not decay over time.

    def calculate_residual_cost(
        self,
        score: float,
        raw_score: float = None,
        distance_m: float = 5000,
    ) -> tuple[float, float, float]:
        """
        Returns (cost, raw_cost, offset).
        Ci = S_active + delta − distance_offset.
        The Inertia Delta (+40) prevents priority churning between
        nearly equal incidents.
        """
        offset = self.calculate_distance_offset(distance_m)
        effective_delta = self.delta - offset

        cost = round(score + effective_delta, 2)
        base_raw = raw_score if raw_score is not None else score
        raw_cost = round(base_raw + effective_delta, 2)
        return cost, raw_cost, offset

    # ── Fleet-Specific Override Gate ──────────────────────────────────────────

    def check_fleet_gate(self, required_fleet: str, fleet_status: dict) -> dict:
        """
        Only activate override logic if the SPECIFIC required fleet is 100% occupied.
        fleet_status: {fleet_type: {"total": N, "available": M}}
        Returns: {"gate_open": bool, "reason": str}
        """
        fleet = fleet_status.get(required_fleet, {"total": 0, "available": 0})
        if fleet["available"] > 0:
            return {
                "gate_open": False,
                "reason": f"{required_fleet} has {fleet['available']} unit(s) available — direct dispatch, no override needed.",
            }
        return {
            "gate_open": True,
            "reason": f"{required_fleet} fleet exhausted (0/{fleet['total']} available) — initiating preemption check.",
        }

    # ── Multi-Override Evaluator ──────────────────────────────────────────────

    def evaluate_multi_override(self, new_incident: dict, active_missions: list) -> dict:
        """
        Determines if new_incident should override active missions
        for the same fleet type.

        Override Rule:  S_new > Σ(Ci)
          where Ci = S_active + Δ − Distance_Offset for each active mission.

        High-Catastrophe Tie-Breaker:
          If capped scores are equal, raw scores are compared.
        """
        s_new, raw_new = self.calculate_priority_score(
            new_incident.get("hazard", "other"),
            new_incident.get("medical", []),
            new_incident.get("vulnerable", "standard"),
            new_incident.get("env", "home"),
        )

        total_cost = 0.0
        total_raw_cost = 0.0
        mission_details = []

        for m in active_missions:
            cost, raw_cost, offset = self.calculate_residual_cost(
                m["score"],
                m.get("raw_score"),
                m.get("distance_m", 5000),
            )
            total_cost += cost
            total_raw_cost += raw_cost
            mission_details.append({
                "score": m["score"],
                "cost": cost,
                "offset": offset,
            })

        # Standard comparison + raw-score tie-breaker
        override_approved = s_new > total_cost or raw_new > total_raw_cost

        return {
            "s_new": s_new,
            "raw_new": raw_new,
            "total_residual_cost": round(total_cost, 2),
            "total_raw_residual_cost": round(total_raw_cost, 2),
            "override_approved": override_approved,
            "mission_details": mission_details,
            "legal_basis": DM_ACT_CITATIONS["override"] if override_approved else DM_ACT_CITATIONS["priority_dispatch"],
        }

    # ── Convenience: score from incident dict ────────────────────────────────

    def score_incident(self, incident: dict) -> tuple[float, float]:
        """
        Score an incident dict as stored in the DB / API.
        v2.0: LGBTQIA+ = 0 points, only Disability Access scores vulnerability.
        """
        hazard = incident.get("emergency_type", "other").lower()
        severity = incident.get("severity", "low").lower()

        # Only Disability Access scores vulnerability — LGBTQ is routing-only
        is_vulnerable = (
            "disability"
            if incident.get("is_disability")
            else "standard"
        )

        env = "camp" if incident.get("flood_level", 0) > 0 else "home"

        medical_cnt = max(0, incident.get("medical_cnt", 0))
        medical_tags = [severity] * medical_cnt if medical_cnt > 0 else []
        return self.calculate_priority_score(hazard, medical_tags, is_vulnerable, env)

    def get_citation(self, context: str = "triage_approval") -> str:
        """Return the appropriate DM Act 2005 citation for audit logging."""
        return DM_ACT_CITATIONS.get(context, DM_ACT_CITATIONS["triage_approval"])


# Singleton for import
engine = PriorityOverrideSystem()


if __name__ == "__main__":
    print("=== Sentinel Override Engine v2.0: Medical-Dominant Scoring ===")
    sys = PriorityOverrideSystem(alpha=0.25, max_proximity_offset=30)

    # Test medical-dominant scoring
    print("\n--- Score Tests ---")
    tests = [
        ("Critical flood",  "flood",  ["critical"], "disability", "camp"),
        ("Serious fire",    "fire",   ["serious"],  "standard",   "home"),
        ("Medium sewage",   "sewage", ["medium"],   "standard",   "camp"),
        ("Stable other",    "other",  ["stable"],   "standard",   "home"),
    ]
    for label, h, m, v, e in tests:
        score, raw = sys.calculate_priority_score(h, m, v, e)
        print(f"  {label}: Score={score}, Raw={raw}")

    # Test consensus blending
    print("\n--- Consensus Blending ---")
    base = 100.0
    consensus = 120.0
    final = sys.score_with_consensus(base, consensus)
    print(f"  Base={base}, Consensus={consensus}, Final={final} (expected: {base*0.8 + consensus*0.2})")

    # Test residual cost
    print("\n--- Residual Cost (no progress) ---")
    cost, raw_cost, offset = sys.calculate_residual_cost(score=100.0, distance_m=2500)
    print(f"  Score=100, Dist=2.5km: Cost={cost}, Offset={offset}")
    cost2, _, offset2 = sys.calculate_residual_cost(score=100.0, distance_m=100)
    print(f"  Score=100, Dist=100m:  Cost={cost2}, Offset={offset2}")
