"""
test_env_alerts.py — Step 3 district environmental hazard board + its advisory
effect on the priority score. Run with pytest or directly.
"""
import sys, os
sys.path.insert(0, os.path.dirname(__file__))

import pytest
import env_alerts
from env_alerts import (
    env_alert_for, env_hazard_for, nearest_district, _worst_color,
    TRACKED_CATEGORIES, KERALA_DISTRICTS,
)
from priority_engine import engine, KSDMA_HAZARD_CATEGORIES, Tier


# ── Board mechanics ───────────────────────────────────────────────────────────
def test_nearest_district_maps_coords():
    assert nearest_district(8.5005, 76.9550) == "Thiruvananthapuram"
    assert nearest_district(9.85, 76.97) == "Idukki"
    assert nearest_district(None, None) is None


def test_worst_color_ladder():
    assert _worst_color(["Green", "Yellow", "Orange"]) == "Orange"
    assert _worst_color(["Green", "Green"]) == "Green"
    assert _worst_color(["Red", "Orange"]) == "Red"


def test_env_alert_shape_and_value():
    a = env_alert_for(8.5005, 76.9550)        # TVM: worst is Orange
    assert set(a) == {"district", "board", "color", "category", "hazard"}
    assert a["district"] == "Thiruvananthapuram"
    assert a["color"] == "Orange" and a["hazard"] == 0.5
    assert a["category"] in TRACKED_CATEGORIES


def test_unknown_location_is_green_zero():
    a = env_alert_for(None, None)
    assert a["color"] == "Green" and a["hazard"] == 0.0
    assert env_hazard_for(None, None) == 0.0


def test_tracked_categories_are_real_ksdma():
    assert set(TRACKED_CATEGORIES) <= set(KSDMA_HAZARD_CATEGORIES)


def test_refresh_from_source_not_wired():
    with pytest.raises(NotImplementedError):
        env_alerts.refresh_from_source()


# ── Advisory effect on the score (integration with priority_engine) ───────────
def _inc(**kw):
    base = {"emergency_type": "Flood", "flood_level": 2, "medical_cnt": 1,
            "severity": "High", "total_victims": 2}
    base.update(kw)
    return base


def test_env_hazard_raises_score_but_not_tier():
    calm = engine.result_for_incident(_inc(env_hazard=0.0))
    red = engine.result_for_incident(_inc(env_hazard=0.7))
    assert red.score > calm.score, "Red-district incident must score higher"
    assert red.tier == calm.tier, "env nudge must not change the tier"
    assert red.breakdown["hazard"] >= calm.breakdown["hazard"]
    assert red.breakdown["env_hazard"] == 0.7


def test_env_hazard_is_bounded_advisory():
    # Even a max env nudge only moves H (weighted 20), never acuity/magnitude.
    base = engine.result_for_incident(_inc(env_hazard=0.0))
    maxed = engine.result_for_incident(_inc(env_hazard=1.0))
    assert maxed.breakdown["acuity"] == base.breakdown["acuity"]
    assert maxed.breakdown["magnitude"] == base.breakdown["magnitude"]
    # Hazard term contributes at most w_hazard (20) to raw; nudge delta is smaller.
    assert (maxed.raw - base.raw) <= engine.cfg.w_hazard + 0.01


def _run():
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    passed = failed = 0
    for t in tests:
        try:
            t(); print(f"  [PASS] {t.__name__}"); passed += 1
        except BaseException as e:
            print(f"  [FAIL] {t.__name__}: {e}"); failed += 1
    print(f"\nResults: {passed} passed, {failed} failed out of {len(tests)}")
    return failed


if __name__ == "__main__":
    sys.exit(1 if _run() else 0)
