"""
test_allocation_integration.py — end-to-end check that compute_allocation_plan()
(the DB-backed banded allocator) follows priority when the fleet is saturated.

Runs against an ISOLATED temp database (monkeypatched DB_PATH) so it never touches
the real sentinel.db.
"""
import sys, os
sys.path.insert(0, os.path.dirname(__file__))

import pytest
import database


@pytest.fixture
def temp_db(tmp_path, monkeypatch):
    monkeypatch.setattr(database, "DB_PATH", str(tmp_path / "alloc.db"))
    database.init_db()
    yield


def _seed(units, incidents):
    conn = database.get_connection()
    conn.executemany(
        """INSERT INTO rescue_units
           (name, unit_type, boat_type, crew_size, victim_capacity, status, base_lat, base_lon)
           VALUES (?,?,?,?,?,?,?,?)""", units)
    conn.executemany(
        """INSERT INTO incidents
           (phone, severity, priority, medical_cnt, total_victims, emergency_type,
            flood_level, lat, lon, status)
           VALUES (?,?,?,?,?,?,?,?,?,?)""", incidents)
    conn.commit(); conn.close()


def test_scarce_unit_goes_to_far_critical_not_near_low(temp_db):
    import agents
    # 1 NDRF available (scarce) + 2 on standby. flood_level 3 -> NDRF.
    _seed(
        units=[
            ("NDRF-A", "NDRF", "OBM_Boat", 6, 18, "Available", 8.51, 76.95),
            ("NDRF-B", "NDRF", "OBM_Boat", 6, 18, "Standby",   8.51, 76.95),
            ("NDRF-C", "NDRF", "OBM_Boat", 6, 18, "Standby",   8.51, 76.95),
        ],
        incidents=[
            # NEAR low-band (no medical, sits on the unit's base) -> Green
            ("100", "Low", "Standard", 0, 1, "Flood", 3, 8.512, 76.951, "Pending"),
            # FAR high-band (critical, medical) ~25 km away -> Red
            ("200", "Critical", "Standard", 1, 2, "Flood", 3, 8.72, 76.60, "Pending"),
            # NEAR mid (no medical) -> Green
            ("300", "Medium", "Standard", 0, 2, "Flood", 3, 8.515, 76.953, "Pending"),
        ],
    )
    plan = agents.compute_allocation_plan("NDRF")
    assert len(plan) == 1, plan                      # only one unit to give
    served = plan[0]["incident"]
    assert served["severity"] == "Critical", served  # far critical wins over near low


def test_units_drain_in_band_order(temp_db):
    import agents
    # 2 NDRF available, 3 pending: one Red, one Orange-ish, one Green.
    # The two units must go to the two highest bands, leaving the Green unserved.
    _seed(
        units=[
            ("NDRF-A", "NDRF", "OBM_Boat", 6, 18, "Available", 8.51, 76.95),
            ("NDRF-B", "NDRF", "OBM_Boat", 6, 18, "Available", 8.51, 76.95),
            ("NDRF-C", "NDRF", "OBM_Boat", 6, 18, "Standby",   8.51, 76.95),
        ],
        incidents=[
            ("400", "Critical", "Standard", 2, 4, "Flood", 3, 8.52, 76.96, "Pending"),   # Red
            ("500", "High",     "Standard", 1, 2, "Flood", 3, 8.53, 76.94, "Pending"),   # Orange
            ("600", "Low",      "Standard", 0, 1, "Flood", 3, 8.515, 76.951, "Pending"), # Green (nearest!)
        ],
    )
    plan = agents.compute_allocation_plan("NDRF")
    assert len(plan) == 2, plan
    served = {p["incident"]["severity"] for p in plan}
    assert served == {"Critical", "High"}, served    # nearest Green is left waiting


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
