import pytest
from src.utils import haversine_distance, generate_case_id


def test_haversine_same_point():
    # Distance to self should be 0 meters
    dist = haversine_distance(6.1395, 80.1023, 6.1395, 80.1023)
    assert pytest.approx(dist, abs=1e-3) == 0.0


def test_haversine_known_distance():
    # Distance between Galle Fort (6.0268, 80.2170) and Hikkaduwa (6.1395, 80.1023)
    # Expected approx ~18.5 km (18,500 meters)
    dist = haversine_distance(6.0268, 80.2170, 6.1395, 80.1023)
    assert 17500 < dist < 19500


def test_generate_case_id():
    case_id = generate_case_id("Galle", "Hikkaduwa", "ACC", 1)
    assert case_id == "GAL-HIK-ACC-001"

    case_id2 = generate_case_id("GAL", "UNAWATUNA", "RET", 15)
    assert case_id2 == "GAL-UNA-RET-015"
