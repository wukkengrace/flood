"""test_assignment.py — min-cost (Hungarian) allocator + banded triage allocation."""
import sys, os, random
sys.path.insert(0, os.path.dirname(__file__))
import assignment
from assignment import solve_min_cost, assign, assign_banded


def test_hungarian_beats_greedy_cheapest_first():
    # Greedy "take the cheapest cell first" would pick (0,0)=1 then (1,1)=100 -> 101.
    # The optimal assignment is (0,1)=2 + (1,0)=2 -> 4.
    cost = [[1, 2], [2, 100]]
    total = sum(cost[i][j] for i, j in solve_min_cost(cost))
    assert total == 4, (solve_min_cost(cost), total)


def test_priority_overrides_pure_eta():
    # One unit, two incidents: a NEAR low-priority vs a FAR critical.
    units = [{"id": 1}]
    incs = [{"id": "near_low", "eta": 5, "score": 20},
            {"id": "far_crit", "eta": 12, "score": 140}]
    res = assign(units, incs, lambda u, i: i["eta"], lambda i: i["score"], priority_weight=0.3)
    # cost(near_low)=5-6=-1 ; cost(far_crit)=12-42=-30 -> the critical wins the unit.
    assert len(res) == 1 and res[0]["incident"]["id"] == "far_crit", res


def test_rectangular_and_empty():
    assert assign([], [{"id": 1}], lambda u, i: 1, lambda i: 1) == []
    assert assign([{"id": 1}], [], lambda u, i: 1, lambda i: 1) == []
    # 1 unit, 3 incidents -> exactly one match (the cheapest)
    units = [{"id": 1}]
    incs = [{"id": "a", "c": 9}, {"id": "b", "c": 3}, {"id": "c", "c": 7}]
    res = assign(units, incs, lambda u, i: i["c"], lambda i: 0.0)
    assert len(res) == 1 and res[0]["incident"]["id"] == "b", res


# ══════════════════════════════════════════════════════════════════════════════
# BANDED (TRIAGE) ALLOCATION — priority must win when the fleet is saturated
# ══════════════════════════════════════════════════════════════════════════════
_ETA = lambda u, i: abs(u["pos"] - i["pos"])     # ETA ~ distance between positions
_SCORE = lambda i: i["score"]
_BAND = lambda i: i["band"]


def test_banded_far_critical_beats_near_low_when_scarce():
    # One unit. A NEAR low-band incident vs a FAR high-band one.
    # A plain global assign would grab the near low (cheaper ETA-minus-priority);
    # banded triage must serve the high band even though it is far.
    units = [{"id": "U", "pos": 0}]
    incs = [{"id": "near_low",  "band": 1, "pos": 1,  "score": 30},
            {"id": "far_crit",  "band": 3, "pos": 60, "score": 100}]
    # Sanity: the non-banded blend really would pick the near low one here.
    plain = assign(units, incs, _ETA, _SCORE, priority_weight=0.3)
    assert plain[0]["incident"]["id"] == "near_low", plain
    # Banded flips it to the critical.
    res = assign_banded(units, incs, _ETA, _SCORE, _BAND, priority_weight=0.3)
    assert len(res) == 1 and res[0]["incident"]["id"] == "far_crit", res


def test_banded_ultra_tier_served_before_standard():
    # band as (tier, colour_rank); ULTRA=(1,3) must beat a near STANDARD red=(0,3).
    units = [{"id": "U", "pos": 0}]
    incs = [{"id": "std_red",  "band": (0, 3), "pos": 0,  "score": 90},
            {"id": "ultra",    "band": (1, 3), "pos": 40, "score": 110}]
    res = assign_banded(units, incs, _ETA, _SCORE, _BAND)
    assert res[0]["incident"]["id"] == "ultra", res


def test_banded_full_capacity_serves_everyone():
    # Units >= incidents: banded must match all (identical outcome to global assign).
    units = [{"id": u, "pos": p} for u, p in [("A", 0), ("B", 10), ("C", 20)]]
    incs = [{"id": "x", "band": 1, "pos": 0, "score": 20},
            {"id": "y", "band": 3, "pos": 10, "score": 90},
            {"id": "z", "band": 2, "pos": 20, "score": 50}]
    res = assign_banded(units, incs, _ETA, _SCORE, _BAND)
    assert len(res) == 3 and {r["incident"]["id"] for r in res} == {"x", "y", "z"}, res


def test_banded_within_band_picks_nearest():
    # Two same-band incidents, one unit: ETA decides within a band.
    units = [{"id": "U", "pos": 10}]
    incs = [{"id": "far",  "band": 2, "pos": 90, "score": 50},
            {"id": "near", "band": 2, "pos": 12, "score": 50}]
    res = assign_banded(units, incs, _ETA, _SCORE, _BAND)
    assert res[0]["incident"]["id"] == "near", res


def test_banded_empty_inputs():
    assert assign_banded([], [{"id": 1, "band": 1}], _ETA, _SCORE, _BAND) == []
    assert assign_banded([{"id": 1, "pos": 0}], [], _ETA, _SCORE, _BAND) == []


def test_banded_served_count_is_min():
    units = [{"id": i, "pos": i} for i in range(2)]
    incs = [{"id": i, "band": random.randint(0, 3), "pos": i, "score": 10} for i in range(7)]
    res = assign_banded(units, incs, _ETA, _SCORE, _BAND)
    assert len(res) == 2, res                       # exactly #units served


def test_banded_no_priority_inversion_property():
    # STRESS: over many random saturated boards, a served incident must never sit
    # in a lower band than an UNSERVED incident (that would be a triage inversion).
    rng = random.Random(20260618)
    for trial in range(400):
        n_units = rng.randint(1, 6)
        n_incs = rng.randint(1, 12)
        units = [{"id": f"u{i}", "pos": rng.uniform(0, 100)} for i in range(n_units)]
        incs = [{"id": f"i{j}", "band": rng.randint(0, 3),
                 "pos": rng.uniform(0, 100), "score": rng.uniform(0, 150)}
                for j in range(n_incs)]
        res = assign_banded(units, incs, _ETA, _SCORE, _BAND)
        served = {r["incident"]["id"] for r in res}
        served_bands = [i["band"] for i in incs if i["id"] in served]
        unserved_bands = [i["band"] for i in incs if i["id"] not in served]
        assert len(res) == min(n_units, n_incs), (trial, len(res))
        if served_bands and unserved_bands:
            # every served band >= every unserved band (no inversion)
            assert min(served_bands) >= max(unserved_bands), (
                trial, served_bands, unserved_bands)
        # each unit used at most once
        assert len({id(r["unit"]) for r in res}) == len(res), trial


def test_banded_priority_holds_without_scipy():
    # The triage guarantee must not depend on scipy: with the greedy fallback the
    # high band is still served first (banding is independent of the within-band solver).
    orig = assignment._HAVE_SCIPY
    try:
        assignment._HAVE_SCIPY = False
        units = [{"id": "U", "pos": 0}]
        incs = [{"id": "near_low", "band": 1, "pos": 1,  "score": 30},
                {"id": "far_crit", "band": 3, "pos": 60, "score": 100}]
        res = assign_banded(units, incs, _ETA, _SCORE, _BAND)
        assert res[0]["incident"]["id"] == "far_crit", res
    finally:
        assignment._HAVE_SCIPY = orig


def test_solve_min_cost_returns_valid_matching_stress():
    # Large random matrices: result must be a valid matching (distinct rows & cols,
    # size == min(rows, cols)) regardless of solver path.
    rng = random.Random(7)
    for _ in range(120):
        rows, cols = rng.randint(1, 9), rng.randint(1, 9)
        cost = [[rng.uniform(-50, 50) for _ in range(cols)] for _ in range(rows)]
        pairs = solve_min_cost(cost)
        assert len(pairs) == min(rows, cols)
        assert len({r for r, _ in pairs}) == len(pairs)     # rows distinct
        assert len({c for _, c in pairs}) == len(pairs)     # cols distinct


def test_solve_min_cost_optimal_vs_bruteforce_small():
    # On small squares the Hungarian total must equal the brute-force optimum.
    import itertools
    rng = random.Random(99)
    for _ in range(60):
        n = rng.randint(1, 5)
        cost = [[rng.uniform(0, 20) for _ in range(n)] for _ in range(n)]
        got = sum(cost[i][j] for i, j in solve_min_cost(cost))
        best = min(sum(cost[i][p[i]] for i in range(n))
                   for p in itertools.permutations(range(n)))
        assert abs(got - best) < 1e-6, (got, best)


def _run():
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    p = f = 0
    for t in tests:
        try:
            t(); print(f"  [PASS] {t.__name__}"); p += 1
        except AssertionError as e:
            print(f"  [FAIL] {t.__name__}: {e}"); f += 1
    print(f"\nResults: {p} passed, {f} failed out of {len(tests)}")
    return f


if __name__ == "__main__":
    sys.exit(1 if _run() else 0)
