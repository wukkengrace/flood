"""test_assignment.py — min-cost (Hungarian) allocator."""
import sys, os
sys.path.insert(0, os.path.dirname(__file__))
from assignment import solve_min_cost, assign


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
