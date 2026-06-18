"""
test_priority_engine.py — table-driven proof that the v3 engine fixes the
seven v2 correctness holes. Run directly (`python test_priority_engine.py`)
or under pytest.
"""
import sys, os
sys.path.insert(0, os.path.dirname(__file__))

from priority_engine import (
    engine, Victim, Tier, PriorityOverrideSystem, PriorityConfig,
    IMD_ALERT_LEVELS, SEVERITY_TO_ALERT, PriorityResult,
)


def _inc(**kw):
    base = {"emergency_type": "Flood", "flood_level": 0, "medical_cnt": 0,
            "severity": "Low", "total_victims": 1}
    base.update(kw)
    return base


# ── #1 flood_level drives the score ───────────────────────────────────────────
def test_flood_level_monotonic():
    scores = [
        engine.score_incident(_inc(flood_level=lvl, medical_cnt=1, severity="High",
                                   total_victims=1))[0]
        for lvl in (1, 2, 3, 4, 5)
    ]
    assert scores == sorted(scores), f"flood level not monotonic: {scores}"
    assert scores[-1] > scores[0], f"L5 ({scores[-1]}) must beat L1 ({scores[0]})"


def test_hazard_probabilistic_or_saturates():
    h = engine.hazard("Fire", 5)           # two near-1.0 hazards compounded
    assert 0.0 <= h <= 1.0
    assert h >= engine.hazard("Fire", 0)   # adding flood can only escalate
    assert h >= engine.hazard("Other", 5)


# ── #2 ULTRA is a real tier that jumps the queue ──────────────────────────────
def test_ultra_outranks_single_critical():
    ultra = _inc(flood_level=3, medical_cnt=5, severity="High",
                 total_victims=50, priority="ULTRA_PRIORITY")
    crit = _inc(flood_level=3, medical_cnt=1, severity="Critical", total_victims=2)
    assert engine.result_for_incident(ultra).tier == Tier.ULTRA
    assert engine.result_for_incident(crit).tier == Tier.STANDARD
    # Lexicographic key: ULTRA must sort ahead regardless of capped score.
    assert engine.incident_sort_key(ultra) > engine.incident_sort_key(crit)


# ── #3 per-victim mix is honoured (not collapsed to all-max) ──────────────────
def test_density_uses_real_per_victim_severity():
    mixed = _inc(total_victims=3, medical_cnt=3, severity="Critical",
                 victims=[{"needs_medical": True, "severity": "Critical"},
                          {"needs_medical": True, "severity": "Low"},
                          {"needs_medical": True, "severity": "Low"}])
    all_crit = _inc(total_victims=3, medical_cnt=3, severity="Critical",
                    victims=[{"needs_medical": True, "severity": "Critical"}] * 3)
    one_crit = _inc(total_victims=1, medical_cnt=1, severity="Critical",
                    victims=[{"needs_medical": True, "severity": "Critical"}])
    s_mixed = engine.score_incident(mixed)[1]
    s_all = engine.score_incident(all_crit)[1]
    s_one = engine.score_incident(one_crit)[1]
    # A mixed [critical, low, low] must rank below [critical]*3 ...
    assert s_mixed < s_all, f"mixed {s_mixed} should be < all-critical {s_all}"
    # ... and above a lone critical (the extra two heads still add magnitude).
    assert s_mixed > s_one, f"mixed {s_mixed} should be > one critical {s_one}"


# ── #4 shelter-only head count is visible ─────────────────────────────────────
def test_shelter_only_headcount_matters():
    one = engine.score_incident(_inc(flood_level=2, total_victims=1, medical_cnt=0))[1]
    eight = engine.score_incident(_inc(flood_level=2, total_victims=8, medical_cnt=0))[1]
    assert eight > one, f"8 stranded ({eight}) must outrank 1 stranded ({one})"


# ── #6 override is pairwise (succeeds under load) ─────────────────────────────
def test_override_pairwise_under_load():
    # A strong new incident vs TWO active missions. The old summed rule made this
    # impossible (Σcost ≈ 2×(score+40)); pairwise only needs to beat the weakest.
    new = _inc(flood_level=5, medical_cnt=3, severity="Critical", total_victims=10)
    active = [
        {"score": 70.0, "raw_score": 70.0, "distance_m": 5000},   # weakest
        {"score": 140.0, "raw_score": 180.0, "distance_m": 5000},
    ]
    res = engine.evaluate_multi_override(new, active)
    assert res["override_approved"], res
    # weakest cost is what we compare against, not the sum
    assert res["weakest_residual_cost"] <= res["s_new"] or res["tier"] == int(Tier.ULTRA)


def test_override_rejected_against_strong_field():
    weak_new = _inc(flood_level=1, medical_cnt=0, total_victims=1)
    active = [{"score": 145.0, "raw_score": 200.0, "distance_m": 5000}]
    res = engine.evaluate_multi_override(weak_new, active)
    assert not res["override_approved"], res


# ── should_override typed primitive ───────────────────────────────────────────
def test_should_override_tier_and_margin():
    r_ultra = engine.result_for_incident(_inc(total_victims=50, priority="ULTRA_PRIORITY"))
    r_std = engine.result_for_incident(_inc(total_victims=2, medical_cnt=1, severity="Critical"))
    assert engine.should_override(r_ultra, r_std)        # ULTRA preempts STANDARD
    # Equal tier: a marginally higher score must clear the inertia margin to win.
    from priority_engine import PriorityResult
    a = PriorityResult(Tier.STANDARD, 100.0, 100.0)
    b = PriorityResult(Tier.STANDARD, 110.0, 110.0)      # +10 < inertia_margin(25)
    assert not engine.should_override(b, a, distance_m=5000)
    c = PriorityResult(Tier.STANDARD, 130.0, 130.0)      # +30 > inertia_margin
    assert engine.should_override(c, a, distance_m=5000)


# ── #7 vulnerability bumps (child/elderly/disability), LGBTQ = 0 ───────────────
def test_vulnerability_bumps():
    plain = Victim(needs_medical=True, severity="medium").acuity()
    child = Victim(needs_medical=True, severity="medium", is_child=True).acuity()
    disab = Victim(needs_medical=True, severity="medium", is_disability=True).acuity()
    assert child > plain and disab > plain
    assert Victim(needs_medical=True, severity="critical", is_disability=True).acuity() == 1.0  # capped


# ── KSDMA/IMD colour band derived from the score (Step 2) ─────────────────────
def test_alert_band_climbs_with_score():
    # As severity/flood escalate, the official colour must climb Green→Red.
    order = ["Green", "Yellow", "Orange", "Red"]
    colors = [
        engine.alert_for_incident(_inc(flood_level=0, medical_cnt=0, total_victims=1))["color"],          # green
        engine.alert_for_incident(_inc(flood_level=1, medical_cnt=1, severity="Medium", total_victims=1))["color"],  # yellow
        engine.alert_for_incident(_inc(flood_level=3, medical_cnt=1, severity="High", total_victims=1))["color"],    # orange
        engine.alert_for_incident(_inc(flood_level=5, medical_cnt=1, severity="Critical", total_victims=1))["color"],# red
    ]
    idx = [order.index(c) for c in colors]
    assert idx == sorted(idx), f"colour band not monotonic with severity: {colors}"
    assert colors[0] == "Green" and colors[-1] == "Red", colors


def test_ultra_is_always_red():
    ultra = _inc(flood_level=1, medical_cnt=0, total_victims=50, priority="ULTRA_PRIORITY")
    assert engine.result_for_incident(ultra).tier == Tier.ULTRA
    # Even with a low per-victim acuity, ULTRA must read Red.
    assert engine.alert_for_incident(ultra)["color"] == "Red"


def test_alert_level_shape_and_breakdown():
    a = engine.alert_for_incident(_inc(flood_level=5, medical_cnt=1, severity="Critical"))
    assert set(a) == {"color", "label", "action"}
    assert a["label"] == IMD_ALERT_LEVELS["Red"]["label"]
    # The colour is also embedded in the score breakdown for the ledger/UI.
    res = engine.result_for_incident(_inc(flood_level=5, medical_cnt=1, severity="Critical"))
    assert res.breakdown["alert_color"] == "Red"


def test_severity_to_alert_map_is_complete():
    assert SEVERITY_TO_ALERT == {"critical": "Red", "high": "Orange",
                                 "medium": "Yellow", "low": "Green"}
    assert set(SEVERITY_TO_ALERT.values()) <= set(IMD_ALERT_LEVELS)


def test_alert_band_cutoffs_are_tunable():
    # Re-banding via config must not touch the score, only the label.
    strict = PriorityOverrideSystem(PriorityConfig(alert_red=200.0, alert_orange=200.0,
                                                   alert_yellow=200.0))
    r = PriorityResult(Tier.STANDARD, 100.0, 100.0)
    assert engine.alert_color(r.tier, r.score) == "Red"     # default cutoffs
    assert strict.alert_color(r.tier, r.score) == "Green"   # impossible cutoffs → Green


def _run():
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    passed = failed = 0
    for t in tests:
        try:
            t()
            print(f"  [PASS] {t.__name__}")
            passed += 1
        except AssertionError as e:
            print(f"  [FAIL] {t.__name__}: {e}")
            failed += 1
    print(f"\nResults: {passed} passed, {failed} failed out of {len(tests)}")
    if failed == 0:
        print("ALL TESTS PASSED")
    return failed


if __name__ == "__main__":
    sys.exit(1 if _run() else 0)
