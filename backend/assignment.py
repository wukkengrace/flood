"""
assignment.py — Global min-cost unit<->incident allocation (Hungarian).

Replaces greedy "first-come nearest" dispatch: instead of each incident grabbing
the closest free unit (so a critical victim two streets over can be starved by a
lower-priority queue-jumper), we solve the whole board at once.

    cost(unit, incident) = ETA(unit -> incident)  -  priority_weight * priority(incident)

Minimising total cost favours assignments that get high-priority incidents onto
low-ETA units. Uses scipy's linear_sum_assignment (true Hungarian) when present;
falls back to a greedy global-min matching otherwise. Pure / dependency-injected
(no DB or engine imports) so it is trivially unit-testable.
"""
from collections import defaultdict
from typing import Callable, Any, List, Tuple

try:
    from scipy.optimize import linear_sum_assignment
    import numpy as np
    _HAVE_SCIPY = True
except Exception:  # pragma: no cover - scipy optional
    _HAVE_SCIPY = False

DEFAULT_PRIORITY_WEIGHT = 0.3   # ETA-minutes of "discount" per priority point


def solve_min_cost(cost: List[List[float]]) -> List[Tuple[int, int]]:
    """Return (row, col) pairs minimising total cost. rows=units, cols=incidents."""
    if not cost or not cost[0]:
        return []
    rows, cols = len(cost), len(cost[0])
    if _HAVE_SCIPY:
        r, c = linear_sum_assignment(np.array(cost, dtype=float))
        return list(zip(r.tolist(), c.tolist()))
    # Greedy fallback: repeatedly take the globally cheapest still-free pair.
    used_r, used_c, pairs = set(), set(), []
    for _, i, j in sorted((cost[i][j], i, j) for i in range(rows) for j in range(cols)):
        if i in used_r or j in used_c:
            continue
        used_r.add(i); used_c.add(j); pairs.append((i, j))
        if len(pairs) == min(rows, cols):
            break
    return pairs


def assign(
    units: List[Any],
    incidents: List[Any],
    eta_fn: Callable[[Any, Any], float],
    score_fn: Callable[[Any], float],
    priority_weight: float = DEFAULT_PRIORITY_WEIGHT,
) -> List[dict]:
    """
    Optimally match units to incidents.

    eta_fn(unit, incident) -> float (minutes); score_fn(incident) -> float.
    Returns a list of {unit, incident, eta, cost}, one per matched pair.
    """
    if not units or not incidents:
        return []
    cost = [[eta_fn(u, inc) - priority_weight * score_fn(inc) for inc in incidents]
            for u in units]
    out = []
    for i, j in solve_min_cost(cost):
        out.append({
            "unit": units[i],
            "incident": incidents[j],
            "eta": eta_fn(units[i], incidents[j]),
            "cost": round(cost[i][j], 2),
        })
    return out


def assign_banded(
    units: List[Any],
    incidents: List[Any],
    eta_fn: Callable[[Any, Any], float],
    score_fn: Callable[[Any], float],
    band_fn: Callable[[Any], Any],
    priority_weight: float = DEFAULT_PRIORITY_WEIGHT,
) -> List[dict]:
    """
    Triage-aware allocation for scarce fleets.

    A pure ETA-minus-priority blend can let a *near low-priority* incident starve
    a *far high-priority* one when the ETA gap exceeds the priority discount. Under
    saturation that is the wrong call for life-safety: we must serve the most urgent
    incidents first, even if they are farther away.

    band_fn(incident) -> orderable band key (HIGHER = more urgent, e.g.
    (tier, colour_rank)). Incidents are grouped by band and units are allocated
    band-by-band, most-urgent first. Within a band, `assign` minimises ETA (with the
    usual small priority nudge). Consequence: when units run out, only lower bands go
    unserved, never a higher one. With units >= incidents this is identical to a
    single global `assign` (every band gets matched).

    Returns the same {unit, incident, eta, cost} dicts as `assign`.
    """
    if not units or not incidents:
        return []
    groups = defaultdict(list)
    for inc in incidents:
        groups[band_fn(inc)].append(inc)

    out: List[dict] = []
    remaining = list(units)
    for band in sorted(groups, reverse=True):          # most-urgent band first
        if not remaining:
            break
        matched = assign(remaining, groups[band], eta_fn, score_fn, priority_weight)
        out += matched
        used = {id(m["unit"]) for m in matched}
        remaining = [u for u in remaining if id(u) not in used]
    return out
