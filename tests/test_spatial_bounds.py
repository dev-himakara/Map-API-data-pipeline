"""
Unit tests for the centralized operational spatial bounding box configuration,
coordinate sanity validation, and geometry construction.

These tests use synthetic coordinates only and make zero external network or API calls.
"""

import pytest
import yaml
from pathlib import Path

from src.spatial_bounds import (
    OperationalBBox,
    load_operational_bbox,
    is_within_operational_bbox,
    validate_coordinates,
    create_point_geometry
)
from src.config_loader import ConfigLoader


@pytest.fixture
def default_bbox() -> OperationalBBox:
    """Fixture providing the standard Sri Lanka operational bounding box."""
    return OperationalBBox(
        min_lat=5.91,
        max_lat=9.83,
        min_lon=79.52,
        max_lon=81.88
    )


# 1. Strictly inside
def test_strictly_inside_coordinate_accepted(default_bbox):
    # Colombo / Weligama approx synthetic coordinates
    lat, lon = 6.9271, 79.8612
    assert is_within_operational_bbox(lat, lon, default_bbox) is True
    valid, diag = validate_coordinates(lat, lon, default_bbox)
    assert valid is True
    assert diag is None


# 2. Exactly on all four bounds (inclusive)
def test_boundary_coordinates_accepted_inclusively(default_bbox):
    # Southernmost bound (min_lat)
    assert is_within_operational_bbox(5.91, 80.0, default_bbox) is True
    # Northernmost bound (max_lat)
    assert is_within_operational_bbox(9.83, 80.0, default_bbox) is True
    # Westernmost bound (min_lon)
    assert is_within_operational_bbox(7.0, 79.52, default_bbox) is True
    # Easternmost bound (max_lon)
    assert is_within_operational_bbox(7.0, 81.88, default_bbox) is True

    # All 4 exact corners
    assert is_within_operational_bbox(5.91, 79.52, default_bbox) is True
    assert is_within_operational_bbox(5.91, 81.88, default_bbox) is True
    assert is_within_operational_bbox(9.83, 79.52, default_bbox) is True
    assert is_within_operational_bbox(9.83, 81.88, default_bbox) is True

    for lat, lon in [(5.91, 79.52), (5.91, 81.88), (9.83, 79.52), (9.83, 81.88)]:
        valid, diag = validate_coordinates(lat, lon, default_bbox)
        assert valid is True
        assert diag is None


# 3. Just outside each bound rejected
def test_coordinates_just_outside_bounds_rejected(default_bbox):
    epsilon = 0.0001

    # South of min_lat
    valid, diag = validate_coordinates(5.91 - epsilon, 80.0, default_bbox)
    assert valid is False
    assert "Latitude" in diag

    # North of max_lat
    valid, diag = validate_coordinates(9.83 + epsilon, 80.0, default_bbox)
    assert valid is False
    assert "Latitude" in diag

    # West of min_lon
    valid, diag = validate_coordinates(7.0, 79.52 - epsilon, default_bbox)
    assert valid is False
    assert "Longitude" in diag

    # East of max_lon
    valid, diag = validate_coordinates(7.0, 81.88 + epsilon, default_bbox)
    assert valid is False
    assert "Longitude" in diag


# 4. Likely lat/lon reversal detected and diagnosed
def test_lat_lon_reversal_diagnostic(default_bbox):
    # Reversed: latitude in [79.52, 81.88], longitude in [5.91, 9.83]
    reversed_lat, reversed_lon = 80.20, 6.05
    valid, diag = validate_coordinates(reversed_lat, reversed_lon, default_bbox)
    assert valid is False
    assert "Likely latitude/longitude reversal detected" in diag
    assert "reversal" in diag.lower()


# 5. Missing, malformed, non-numeric, or logically invalid configuration raises clear error
def test_logically_invalid_bounds():
    # min_lat >= max_lat
    with pytest.raises(ValueError, match="min_lat.*must be strictly less than max_lat"):
        OperationalBBox(min_lat=9.83, max_lat=5.91, min_lon=79.52, max_lon=81.88)

    # min_lon >= max_lon
    with pytest.raises(ValueError, match="min_lon.*must be strictly less than max_lon"):
        OperationalBBox(min_lat=5.91, max_lat=9.83, min_lon=82.0, max_lon=81.88)

    # non-numeric type
    with pytest.raises(TypeError, match="must be numeric"):
        OperationalBBox(min_lat="five", max_lat=9.83, min_lon=79.52, max_lon=81.88)


def test_missing_config_raises_key_error():
    empty_cfg = {}
    with pytest.raises(KeyError, match="sri_lanka_operational_bbox"):
        load_operational_bbox(empty_cfg)

    incomplete_cfg = {
        "sri_lanka_operational_bbox": {
            "min_lat": 5.91,
            "max_lat": 9.83,
            # min_lon and max_lon missing
        }
    }
    with pytest.raises(KeyError, match="missing required keys"):
        load_operational_bbox(incomplete_cfg)


# 6. Loaded dynamically from configuration (single source of truth)
def test_loaded_dynamically_from_yaml_config():
    config_path = Path("config/settings.yaml")
    assert config_path.exists(), "config/settings.yaml must exist"

    loader = ConfigLoader()
    bbox = loader.get_operational_bbox()

    assert isinstance(bbox, OperationalBBox)
    assert bbox.min_lat == 5.91
    assert bbox.max_lat == 9.83
    assert bbox.min_lon == 79.52
    assert bbox.max_lon == 81.88


# 7. Coordinate order in geometry creation: (x, y) = (lon, lat)
def test_point_geometry_order():
    lat = 6.035
    lon = 80.217
    pt = create_point_geometry(lat, lon)
    # In Shapely Point, pt.x is lon, pt.y is lat
    assert pt.x == lon
    assert pt.y == lat
