"""
env_alerts.py — District-level environmental hazard board (Step 3).

Turns KSDMA's public early-warning categories (rainfall, dam level, flood) into a
per-district colour board, then converts the district an incident sits in into an
ADVISORY hazard nudge that compounds with the incident's own hazards inside
priority_engine. An SOS in a district under a Red dam-level / rainfall warning
scores a little more urgent than the same SOS in a calm district — but the nudge
is bounded (priority_engine.ENV_ALERT_HAZARD, weighted w_hazard) and can never
outrank victim acuity or flip the ULTRA tier.

──────────────────────────────────────────────────────────────────────────────
DATA PROVENANCE  (read before treating any of this as operational truth)
──────────────────────────────────────────────────────────────────────────────
The colour board below is a MODELLED monsoon-season snapshot, not a live KSDMA
feed. KSDMA publishes the real signals as daily PDFs (KSEB + Irrigation reservoir
levels) and IMD gauge data (100 AWS / 36 ARG), which are not cleanly fetchable
here. District centroids are public, approximate coordinates. The structure
mirrors sdma.kerala.gov.in → Early Warning Systems so the modelled board can be
swapped for the parsed real feed via refresh_from_source() without touching the
scoring path. Daily snapshots are a NUDGE, not a gate for life-safety dispatch.
"""

from datetime import date

from haversine import haversine
from priority_engine import ENV_ALERT_HAZARD, IMD_ALERT_LEVELS, KSDMA_HAZARD_CATEGORIES

# Colour severity ladder, derived from the engine's ordered band table.
_COLOR_ORDER = list(IMD_ALERT_LEVELS)          # ["Green","Yellow","Orange","Red"]

# Flood-relevant subset of KSDMA's nine public warning categories.
TRACKED_CATEGORIES = ("rainfall", "dam_level", "flood")

# ── Kerala district centroids (approximate, public) ───────────────────────────
KERALA_DISTRICTS = {
    "Thiruvananthapuram": (8.52, 76.94),
    "Kollam":             (8.89, 76.61),
    "Pathanamthitta":     (9.26, 76.78),
    "Alappuzha":          (9.50, 76.34),
    "Kottayam":           (9.59, 76.52),
    "Idukki":             (9.85, 76.97),
    "Ernakulam":          (9.98, 76.29),
    "Thrissur":           (10.52, 76.21),
    "Palakkad":           (10.78, 76.65),
    "Malappuram":         (11.05, 76.07),
    "Kozhikode":          (11.25, 75.78),
    "Wayanad":            (11.69, 76.13),
    "Kannur":             (11.87, 75.37),
    "Kasaragod":          (12.50, 75.00),
}

# ── Modelled current board (monsoon snapshot — NOT a live feed) ───────────────
CURRENT_ALERTS = {
    "Thiruvananthapuram": {"rainfall": "Orange", "dam_level": "Yellow", "flood": "Orange"},
    "Kollam":             {"rainfall": "Yellow", "dam_level": "Green",  "flood": "Yellow"},
    "Pathanamthitta":     {"rainfall": "Orange", "dam_level": "Orange", "flood": "Red"},
    "Alappuzha":          {"rainfall": "Yellow", "dam_level": "Green",  "flood": "Orange"},
    "Kottayam":           {"rainfall": "Yellow", "dam_level": "Yellow", "flood": "Orange"},
    "Idukki":             {"rainfall": "Red",    "dam_level": "Red",    "flood": "Orange"},
    "Ernakulam":          {"rainfall": "Orange", "dam_level": "Yellow", "flood": "Orange"},
    "Thrissur":           {"rainfall": "Orange", "dam_level": "Orange", "flood": "Yellow"},
    "Palakkad":           {"rainfall": "Yellow", "dam_level": "Yellow", "flood": "Green"},
    "Malappuram":         {"rainfall": "Orange", "dam_level": "Yellow", "flood": "Yellow"},
    "Kozhikode":          {"rainfall": "Orange", "dam_level": "Green",  "flood": "Yellow"},
    "Wayanad":            {"rainfall": "Red",    "dam_level": "Green",  "flood": "Orange"},
    "Kannur":             {"rainfall": "Yellow", "dam_level": "Green",  "flood": "Green"},
    "Kasaragod":          {"rainfall": "Green",  "dam_level": "Green",  "flood": "Green"},
}

# Sanity check at import: modelled categories must be real KSDMA categories.
assert set(TRACKED_CATEGORIES) <= set(KSDMA_HAZARD_CATEGORIES), "unknown KSDMA category"

_LAST_REFRESHED = date(2026, 6, 18).isoformat()  # modelled snapshot date


def _worst_color(colors) -> str:
    """Highest-severity colour in an iterable (Green < Yellow < Orange < Red)."""
    worst = "Green"
    for c in colors:
        if c in _COLOR_ORDER and _COLOR_ORDER.index(c) > _COLOR_ORDER.index(worst):
            worst = c
    return worst


def nearest_district(lat, lon) -> str | None:
    """District whose centroid is closest to the point (great-circle)."""
    if lat is None or lon is None:
        return None
    return min(KERALA_DISTRICTS,
               key=lambda d: haversine(float(lat), float(lon), *KERALA_DISTRICTS[d]))


def district_board(district: str) -> dict:
    """Per-category colour board for a district (defaults to all-Green)."""
    return CURRENT_ALERTS.get(district, {c: "Green" for c in TRACKED_CATEGORIES})


def env_alert_for(lat, lon) -> dict:
    """
    Environmental alert summary for an incident location:
      {district, board, color (worst), category (driver), hazard}
    `hazard` is the 0..1 nudge fed to priority_engine. Unknown location -> Green/0.
    """
    district = nearest_district(lat, lon)
    if district is None:
        return {"district": None, "board": {}, "color": "Green",
                "category": None, "hazard": 0.0}
    board = district_board(district)
    worst = _worst_color(board.values())
    # The category that drives the worst colour (first match) — for explainability.
    driver = next((cat for cat, col in board.items() if col == worst), None)
    return {
        "district": district,
        "board": board,
        "color": worst,
        "category": driver,
        "hazard": ENV_ALERT_HAZARD.get(worst, 0.0),
    }


def env_hazard_for(lat, lon) -> float:
    """Convenience: just the 0..1 advisory hazard nudge for a location."""
    return env_alert_for(lat, lon)["hazard"]


def current_board() -> dict:
    """Full board for the API / admin transparency surface."""
    districts = []
    for name, (lat, lon) in KERALA_DISTRICTS.items():
        board = district_board(name)
        worst = _worst_color(board.values())
        districts.append({
            "district": name, "lat": lat, "lon": lon, "board": board,
            "color": worst, "hazard": ENV_ALERT_HAZARD.get(worst, 0.0),
        })
    districts.sort(key=lambda d: -_COLOR_ORDER.index(d["color"]))
    return {
        "updated": _LAST_REFRESHED,
        "source": "modelled",       # flip to "ksdma" once refresh_from_source() is wired
        "categories": list(TRACKED_CATEGORIES),
        "districts": districts,
        "note": "Modelled monsoon snapshot — NOT a live KSDMA feed. Advisory nudge only.",
    }


def refresh_from_source() -> dict:
    """
    Pull the live board from KSDMA's public signals and replace CURRENT_ALERTS.

    NOT YET WIRED. The real pipeline would:
      1. Fetch the daily dam-level PDFs (KSEB + Irrigation) from
         sdma.kerala.gov.in/dam-water-level/ and parse each reservoir's
         blue/orange/red alert state -> per-district `dam_level` colour.
      2. Fetch IMD rainfall (100 AWS / 36 ARG gauges) and map district 24h
         accumulation onto the IMD rainfall colour bands -> `rainfall`.
      3. Derive `flood` from CWC/KSDMA river-level warnings where available.
      4. Aggregate to the worst colour per district, set source="ksdma", and
         stamp `updated` with the fetch time.
    Until then this raises so callers never mistake stale model data for live.
    """
    raise NotImplementedError(
        "Live KSDMA dam-PDF / IMD-rainfall ingestion not yet wired; "
        "using modelled CURRENT_ALERTS. See docstring for the integration plan."
    )


if __name__ == "__main__":
    print("=== Step 3: district environmental alert board (modelled) ===")
    for lat, lon, label in [
        (8.5005, 76.9550, "TVM city"),
        (9.85, 76.97, "Idukki (dams)"),
        (9.26, 76.78, "Pathanamthitta (Pamba)"),
        (12.50, 75.00, "Kasaragod (calm)"),
    ]:
        a = env_alert_for(lat, lon)
        print(f"  {label:24} -> {a['district']:18} worst={a['color']:6} "
              f"({a['category']}) hazard={a['hazard']}")
