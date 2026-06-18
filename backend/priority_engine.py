"""
priority_engine.py — Sentinel Override Engine v3.0
Multi-dimensional dispatch priority scoring for Sentinel-AI.

v3.0 redesign — fixes seven correctness holes in v2.0:
  #1 flood_level now DRIVES hazard (probabilistic-OR), not just a camp/home flag
  #2 ULTRA mass-casualty is a real Tier that always outranks STANDARD in the queue
  #3 per-victim acuity feeds the density coefficient (no single-severity collapse)
  #4 every victim (incl. shelter-only) contributes magnitude — head-count matters
  #5 Environment term dropped (it double-counted flood); weights rebalanced
  #6 override is PAIRWISE against the single weakest mission, not the SUM of all
  #7 child/elderly/disability vulnerability bumps; LLM consensus stays advisory-only

Scoring model:
    a_max     = highest victim acuity
    magnitude = a_max + alpha * Σ(other acuities)        (density coefficient)
    H         = probabilistic-OR of emergency + flood + extra hazards (≤ 1.0)
    raw       = w_acuity*a_max + w_magnitude*magnitude + w_hazard*H
    score     = min(raw, cap)                            (capped, for ordering/UI)

Queue order is lexicographic: (Tier, score, raw) — ULTRA first, then capped
score, then uncapped raw as the high-catastrophe tie-breaker.

The class is still named PriorityOverrideSystem and exported as the `engine`
singleton so existing imports keep working; score_incident / score_with_consensus /
check_fleet_gate / evaluate_multi_override are thin adapters over the new model.
"""

import math
from dataclasses import dataclass, field
from enum import IntEnum


# ── DM Act 2005 Legal Citations ──────────────────────────────────────────────
DM_ACT_CITATIONS = {
    "priority_dispatch": "DM Act 2005, Section 34 — Duties of District Authority for disaster response allocation",
    "override": "DM Act 2005, Section 30 — State Authority empowered to override local allocations for life-threatening emergencies",
    "triage_approval": "DM Act 2005, Section 38(2) — Severity-based triage mandated; no political status may alter allocation",
    "resource_audit": "DM Act 2005, Section 34(j) — Ensuring transparent and equitable distribution of relief resources",
}


# ── Tunable model constants ──────────────────────────────────────────────────
class Tier(IntEnum):
    STANDARD = 0
    ULTRA = 1               # mass-casualty class — always sorts above STANDARD


# Per-victim medical acuity (needs_medical=True).
SEVERITY_ACUITY = {"critical": 1.0, "high": 0.6, "serious": 0.6,
                   "medium": 0.35, "low": 0.15, "stable": 0.15}
# Baseline acuity for a stranded, non-medical victim (still needs rescue).
SHELTER_BASELINE = 0.10
# Vulnerability bumps (additive, capped at acuity 1.0). LGBTQ deliberately absent → 0 points.
VULN_BUMP = {"disability": 0.20, "child": 0.15, "elderly": 0.15}

# Standalone hazard severities, combined by probabilistic OR.
EMERGENCY_HAZARD = {"fire": 1.0, "electrical": 0.9, "electricity": 0.9,
                    "road": 0.6, "flood": 0.5, "sewage": 0.45,
                    "tree": 0.4, "other": 0.3}
# Flood LEVEL now enters the arithmetic (the central variable of a flood app).
FLOOD_HAZARD = {0: 0.0, 1: 0.3, 2: 0.55, 3: 0.75, 4: 0.9, 5: 1.0}


# ── Official IMD / KSDMA colour-coded warning taxonomy ───────────────────────
# Kerala SDMA and the IMD communicate severity in four colours. We adopt the
# same vocabulary so this engine's output reads the way responders already
# triage (sdma.kerala.gov.in → Early Warning Systems). This is a *presentation*
# band derived from the computed score/tier — it does not change the scoring
# arithmetic, only labels it. Ordered low → high.
IMD_ALERT_LEVELS = {
    "Green":  {"label": "No Warning", "action": "No action - routine monitoring"},
    "Yellow": {"label": "Watch",      "action": "Be aware - stay updated"},
    "Orange": {"label": "Alert",      "action": "Be prepared - ready to respond"},
    "Red":    {"label": "Warning",    "action": "Take action - immediate response"},
}

# Direct map for the stored incident `severity` string (DB CHECK values) onto the
# official colours, for surfaces that have a severity but no computed score.
SEVERITY_TO_ALERT = {
    "critical": "Red", "high": "Orange", "medium": "Yellow", "low": "Green",
}

# Environmental hazard contribution per KSDMA/IMD colour band (Step 3). When a
# district is under a rainfall/dam-level/flood warning, incidents there get an
# ADVISORY nudge: this value enters the probabilistic-OR hazard term (weighted
# w_hazard=20), so it escalates danger toward 1.0 but can never outrank victim
# acuity/magnitude or change the ULTRA tier. Daily PDF snapshots are a nudge,
# not a gate. Tunable.
ENV_ALERT_HAZARD = {"Green": 0.0, "Yellow": 0.25, "Orange": 0.5, "Red": 0.7}

# KSDMA's nine public hazard-warning categories (sdma.kerala.gov.in). Kept here as
# the canonical reference vocabulary; the environmental ones (rainfall/dam_level
# /high_wave/…) are consumed by the Step-3 severity-multiplier pipeline, NOT by
# the per-incident scorer below — listed so both layers share one spelling.
KSDMA_HAZARD_CATEGORIES = (
    "rainfall", "high_wave", "flood", "dam_level", "fisherman_warning",
    "lightning", "strong_wind", "temperature", "ultra_violet",
)


@dataclass(frozen=True)
class Victim:
    needs_medical: bool
    severity: str = "low"
    is_disability: bool = False
    is_child: bool = False
    is_elderly: bool = False

    def acuity(self) -> float:
        base = (SEVERITY_ACUITY.get(self.severity.lower(), 0.15)
                if self.needs_medical else SHELTER_BASELINE)
        bump = (VULN_BUMP["disability"] * self.is_disability
                + VULN_BUMP["child"] * self.is_child
                + VULN_BUMP["elderly"] * self.is_elderly)
        return min(1.0, base + bump)


@dataclass
class PriorityConfig:
    w_acuity: float = 55.0
    w_magnitude: float = 25.0
    w_hazard: float = 20.0
    alpha: float = 0.25               # density coefficient — extra victims count 25%
    cap: float = 150.0
    ultra_victim_threshold: int = 20
    inertia_margin: float = 25.0      # anti-churn guard for pairwise override
    inertia_delta: float = 40.0       # legacy residual-cost inertia (evaluate_multi_override)
    max_distance_discount: float = 20.0
    legacy_max_offset: float = 30.0   # legacy residual-cost distance discount
    near_m: float = 100.0
    far_m: float = 5000.0
    consensus_weight: float = 0.20
    # IMD/KSDMA colour-band cutoffs on the capped 0–cap score scale.
    # score ≥ red → Red, ≥ orange → Orange, ≥ yellow → Yellow, else Green.
    # ULTRA tier is always Red regardless of score.
    alert_red: float = 80.0
    alert_orange: float = 55.0
    alert_yellow: float = 30.0


@dataclass
class PriorityResult:
    tier: Tier
    score: float                      # capped — queue ordering + display
    raw: float                        # uncapped — high-catastrophe tie-break
    breakdown: dict = field(default_factory=dict)   # explainability for ledger/UI


class PriorityOverrideSystem:
    """Sentinel Override Engine v3.0 — acuity × magnitude × hazard scoring."""

    def __init__(self, cfg: PriorityConfig = None, **legacy):
        self.cfg = cfg or PriorityConfig()
        # Legacy kwargs kept so PriorityOverrideSystem(alpha=…, max_proximity_offset=…) still works.
        if "alpha" in legacy:
            self.cfg.alpha = legacy["alpha"]
        if "max_proximity_offset" in legacy:
            self.cfg.legacy_max_offset = legacy["max_proximity_offset"]
        if "consensus_weight" in legacy:
            self.cfg.consensus_weight = legacy["consensus_weight"]
        self.max_score_cap = self.cfg.cap
        self.consensus_weight = self.cfg.consensus_weight

    # ── Hazard (probabilistic OR) ─────────────────────────────────────────────
    def hazard(self, emergency_type: str, flood_level: int, extra=(),
               env_hazard: float = 0.0) -> float:
        """
        Compounding hazards escalate danger but saturate at 1.0.

        env_hazard (0..1) is the surrounding-environment danger from the district's
        current rainfall/dam-level/flood warning (Step 3). It joins the OR like any
        other hazard, so a flood call in a Red-alert district reads more urgent than
        the same call in a calm one, without changing the victim-acuity core.
        """
        present = [EMERGENCY_HAZARD.get(str(emergency_type).lower(), 0.3),
                   FLOOD_HAZARD.get(int(flood_level or 0), 0.0)]
        present += [EMERGENCY_HAZARD.get(str(h).lower(), 0.3) for h in extra]
        present.append(max(0.0, min(1.0, float(env_hazard or 0.0))))
        prod = math.prod(1.0 - max(0.0, min(1.0, h)) for h in present)
        return round(1.0 - prod, 4)

    # ── Official IMD/KSDMA colour band (derived, not a separate scorer) ───────
    def alert_color(self, tier: Tier, score: float) -> str:
        """Map (tier, capped score) → IMD/KSDMA colour. ULTRA is always Red."""
        if tier == Tier.ULTRA or score >= self.cfg.alert_red:
            return "Red"
        if score >= self.cfg.alert_orange:
            return "Orange"
        if score >= self.cfg.alert_yellow:
            return "Yellow"
        return "Green"

    def alert_level(self, result: PriorityResult) -> dict:
        """Full colour band for a result: {color, label, action}."""
        color = self.alert_color(result.tier, result.score)
        meta = IMD_ALERT_LEVELS[color]
        return {"color": color, "label": meta["label"], "action": meta["action"]}

    # ── Core scorer ───────────────────────────────────────────────────────────
    def score_victims(self, victims, emergency_type: str, flood_level: int,
                      extra=(), env_hazard: float = 0.0) -> PriorityResult:
        acuities = sorted((v.acuity() for v in victims), reverse=True) or [0.0]
        a_max = acuities[0]
        magnitude = a_max + self.cfg.alpha * sum(acuities[1:])
        H = self.hazard(emergency_type, flood_level, extra, env_hazard)

        raw = (self.cfg.w_acuity * a_max
               + self.cfg.w_magnitude * magnitude
               + self.cfg.w_hazard * H)
        score = round(min(raw, self.cfg.cap), 2)
        tier = Tier.ULTRA if len(victims) > self.cfg.ultra_victim_threshold else Tier.STANDARD
        return PriorityResult(tier, score, round(raw, 2), {
            "acuity": round(a_max, 3),
            "magnitude": round(magnitude, 3),
            "hazard": round(H, 3),
            "env_hazard": round(float(env_hazard or 0.0), 3),
            "n_victims": len(victims),
            "alert_color": self.alert_color(tier, score),
        })

    def sort_key(self, r: PriorityResult):
        """Lexicographic queue order: ULTRA first, then score, then raw."""
        return (int(r.tier), r.score, r.raw)

    # ── Incident-dict adapters (back-compat surface) ──────────────────────────
    def _victims_from_incident(self, incident: dict):
        """
        Build a Victim list from an incident dict.

        Prefers a real per-victim list at incident['victims'] (so the density
        coefficient operates on genuine mixed severities — fix #3). Falls back to
        reconstructing representative victims from aggregate counts, which still
        fixes #4 (every head counts toward magnitude).
        """
        raw = incident.get("victims")
        if raw:
            out = []
            for v in raw:
                gender = str(v.get("gender", v.get("category", ""))).lower()
                out.append(Victim(
                    needs_medical=bool(v.get("needs_medical", v.get("medical_need", False))),
                    severity=str(v.get("severity", "low")),
                    is_disability=bool(v.get("is_disability", v.get("disability_access", False))),
                    is_child=(gender == "child"),
                    is_elderly=bool(v.get("is_elderly", False)),
                ))
            return out

        medical = max(0, int(incident.get("medical_cnt") or 0))
        total = int(incident.get("total_victims") or 0)
        if total <= 0:
            total = max(medical, 1) if (medical or incident.get("severity")) else 0
        shelter = max(0, total - medical)
        severity = str(incident.get("severity", "low"))
        child_cnt = int(incident.get("child_cnt") or 0)
        is_disability = bool(incident.get("is_disability"))

        victims = []
        for i in range(medical):
            victims.append(Victim(needs_medical=True, severity=severity,
                                  is_disability=(is_disability and i == 0)))
        for i in range(shelter):
            victims.append(Victim(needs_medical=False,
                                  is_disability=(is_disability and medical == 0 and i == 0),
                                  is_child=(i < child_cnt)))
        if not victims:
            victims = [Victim(needs_medical=False)]
        return victims

    def result_for_incident(self, incident: dict) -> PriorityResult:
        """Full PriorityResult (tier + breakdown) for an incident dict."""
        victims = self._victims_from_incident(incident)
        res = self.score_victims(
            victims,
            incident.get("emergency_type", "other"),
            int(incident.get("flood_level") or 0),
            env_hazard=float(incident.get("env_hazard") or 0.0),
        )
        # ULTRA can also be asserted by the stored priority flag or victim count,
        # even when aggregate reconstruction produced < threshold Victim objects.
        total = int(incident.get("total_victims") or len(victims))
        is_ultra = (
            incident.get("priority") == "ULTRA_PRIORITY"
            or total > self.cfg.ultra_victim_threshold
            or res.tier == Tier.ULTRA
        )
        if is_ultra and res.tier != Tier.ULTRA:
            res = PriorityResult(Tier.ULTRA, res.score, res.raw, res.breakdown)
        return res

    def score_incident(self, incident: dict):
        """Back-compat: returns (capped_score, raw_score)."""
        r = self.result_for_incident(incident)
        return r.score, r.raw

    def alert_for_incident(self, incident: dict) -> dict:
        """Official IMD/KSDMA colour band {color,label,action} for an incident."""
        return self.alert_level(self.result_for_incident(incident))

    def incident_sort_key(self, incident: dict):
        """Tier-aware sort key for the dispatch priority queue (sort reverse=True)."""
        return self.sort_key(self.result_for_incident(incident))

    # ── Legacy scorer (kept for the __main__ demo + any external callers) ─────
    def calculate_priority_score(self, hazard_type, medical_tags, is_vulnerable, env_type):
        """Legacy signature, re-expressed on the v3 model. Returns (capped, raw)."""
        if isinstance(medical_tags, str):
            medical_tags = [medical_tags]
        vuln = str(is_vulnerable).lower()
        victims = [
            Victim(needs_medical=True, severity=str(t),
                   is_disability=(vuln in ("disability", "high_risk") and i == 0))
            for i, t in enumerate(medical_tags)
        ]
        if not victims:
            victims = [Victim(needs_medical=False)]
        r = self.score_victims(victims, hazard_type, 0)
        return r.score, r.raw

    # ── Multi-Agent Consensus Blending (unchanged contract) ───────────────────
    def score_with_consensus(self, base_score: float, consensus_score: float) -> float:
        """S_final = S_base × 0.80 + S_consensus × 0.20 (advisory only)."""
        w = self.consensus_weight
        s_final = base_score * (1 - w) + consensus_score * w
        return round(min(s_final, self.cfg.cap), 2)

    # ── Distance flexibility ──────────────────────────────────────────────────
    def calculate_distance_offset(self, distance_m: float) -> float:
        """Legacy residual-cost discount: Near≤100m→30, Far≥5km→0."""
        if distance_m <= self.cfg.near_m:
            return self.cfg.legacy_max_offset
        if distance_m >= self.cfg.far_m:
            return 0.0
        ratio = (distance_m - self.cfg.near_m) / (self.cfg.far_m - self.cfg.near_m)
        return round(self.cfg.legacy_max_offset * (1 - ratio), 2)

    def _distance_discount(self, distance_m: float) -> float:
        """v3 pairwise-override discount (max 20)."""
        if distance_m <= self.cfg.near_m:
            return self.cfg.max_distance_discount
        if distance_m >= self.cfg.far_m:
            return 0.0
        ratio = (distance_m - self.cfg.near_m) / (self.cfg.far_m - self.cfg.near_m)
        return round(self.cfg.max_distance_discount * (1 - ratio), 2)

    def calculate_residual_cost(self, score, raw_score=None, distance_m=5000):
        """Ci = S_active + Δ − distance_offset. Returns (cost, raw_cost, offset)."""
        offset = self.calculate_distance_offset(distance_m)
        effective_delta = self.cfg.inertia_delta - offset
        cost = round(score + effective_delta, 2)
        base_raw = raw_score if raw_score is not None else score
        raw_cost = round(base_raw + effective_delta, 2)
        return cost, raw_cost, offset

    # ── Fleet-Specific Override Gate (unchanged) ──────────────────────────────
    def check_fleet_gate(self, required_fleet: str, fleet_status: dict) -> dict:
        fleet = fleet_status.get(required_fleet, {"total": 0, "available": 0})
        if fleet["available"] > 0:
            return {"gate_open": False,
                    "reason": f"{required_fleet} has {fleet['available']} unit(s) available — direct dispatch, no override needed."}
        return {"gate_open": True,
                "reason": f"{required_fleet} fleet exhausted (0/{fleet['total']} available) — initiating preemption check."}

    # ── Override decisions ────────────────────────────────────────────────────
    def should_override(self, new: PriorityResult, weakest_active: PriorityResult,
                        distance_m: float = 5000) -> bool:
        """
        PAIRWISE: preempt the single least-urgent active mission, never the sum.
        ULTRA always preempts STANDARD; otherwise the new incident must beat the
        weakest mission's score plus an inertia margin (minus a distance discount).
        """
        if new.tier != weakest_active.tier:
            return new.tier > weakest_active.tier
        threshold = (weakest_active.score + self.cfg.inertia_margin
                     - self._distance_discount(distance_m))
        return new.score > threshold

    def evaluate_multi_override(self, new_incident: dict, active_missions: list) -> dict:
        """
        Back-compat override evaluator, now PAIRWISE (fix #6).

        new_incident: full incident dict (scored via the v3 model).
        active_missions: [{"score","raw_score","distance_m"}] for the same fleet.

        The new incident only needs to out-rank the WEAKEST (cheapest to displace)
        active mission — not the sum of all of them — so a legitimate override
        does not become arithmetically impossible the moment 2+ rescues are running.
        """
        res = self.result_for_incident(new_incident)
        s_new, raw_new = res.score, res.raw

        if not active_missions:
            return {
                "s_new": s_new, "raw_new": raw_new,
                "total_residual_cost": 0.0, "weakest_residual_cost": 0.0,
                "total_raw_residual_cost": 0.0,
                "override_approved": True, "tier": int(res.tier),
                "legal_basis": DM_ACT_CITATIONS["override"],
            }

        costs = []
        for m in active_missions:
            cost, raw_cost, offset = self.calculate_residual_cost(
                m["score"], m.get("raw_score"), m.get("distance_m", 5000))
            costs.append((cost, raw_cost, offset))

        weakest_cost, weakest_raw, _ = min(costs, key=lambda c: c[0])
        override_approved = (
            res.tier == Tier.ULTRA
            or s_new > weakest_cost
            or (math.isclose(s_new, weakest_cost) and raw_new > weakest_raw)
        )
        return {
            "s_new": s_new, "raw_new": raw_new,
            "total_residual_cost": round(weakest_cost, 2),     # now = weakest mission's cost
            "weakest_residual_cost": round(weakest_cost, 2),
            "total_raw_residual_cost": round(weakest_raw, 2),
            "override_approved": override_approved,
            "tier": int(res.tier),
            "mission_details": [{"cost": c, "offset": o} for c, _, o in costs],
            "legal_basis": DM_ACT_CITATIONS["override"] if override_approved else DM_ACT_CITATIONS["priority_dispatch"],
        }

    def get_citation(self, context: str = "triage_approval") -> str:
        return DM_ACT_CITATIONS.get(context, DM_ACT_CITATIONS["triage_approval"])


# Singleton for import
engine = PriorityOverrideSystem()


if __name__ == "__main__":
    print("=== Sentinel Override Engine v3.0: acuity × magnitude × hazard ===")
    e = engine

    print("\n--- #1 flood level now matters ---")
    for lvl in (1, 3, 5):
        inc = {"emergency_type": "Flood", "flood_level": lvl, "medical_cnt": 1,
               "severity": "High", "total_victims": 1}
        s, r = e.score_incident(inc)
        print(f"  Flood L{lvl}: score={s} raw={r}")

    print("\n--- #4 head-count visible for shelter-only groups ---")
    for n in (1, 8):
        inc = {"emergency_type": "Flood", "flood_level": 2, "medical_cnt": 0,
               "total_victims": n}
        s, r = e.score_incident(inc)
        print(f"  {n} stranded (no medical): score={s} raw={r}")

    print("\n--- #2 ULTRA outranks a single critical in the queue ---")
    ultra = {"emergency_type": "Flood", "flood_level": 3, "medical_cnt": 5,
             "severity": "High", "total_victims": 50, "priority": "ULTRA_PRIORITY"}
    crit = {"emergency_type": "Flood", "flood_level": 3, "medical_cnt": 1,
            "severity": "Critical", "total_victims": 2}
    print(f"  ULTRA sort_key={e.incident_sort_key(ultra)}")
    print(f"  CRIT  sort_key={e.incident_sort_key(crit)}")

    print("\n--- KSDMA/IMD colour band derived from score ---")
    for name, inc in [
        ("Flood L5, 1 critical", {"emergency_type": "Flood", "flood_level": 5,
                                  "medical_cnt": 1, "severity": "Critical", "total_victims": 1}),
        ("Flood L3, 1 high",     {"emergency_type": "Flood", "flood_level": 3,
                                  "medical_cnt": 1, "severity": "High", "total_victims": 1}),
        ("Flood L1, 1 medium",   {"emergency_type": "Flood", "flood_level": 1,
                                  "medical_cnt": 1, "severity": "Medium", "total_victims": 1}),
        ("1 stranded, no medical",{"emergency_type": "Other", "flood_level": 0,
                                   "medical_cnt": 0, "total_victims": 1}),
        ("ULTRA mass-casualty",  ultra),
    ]:
        a = e.alert_for_incident(inc)
        s, _ = e.score_incident(inc)
        print(f"  {name:24} score={s:6} -> {a['color']:6} ({a['label']}: {a['action']})")
