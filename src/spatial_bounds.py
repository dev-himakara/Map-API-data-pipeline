"""
Operational Spatial Bounding Box Configuration and Coordinate Validation Module

This module serves as the single source of truth for the Sri Lanka operational
query and coordinate-sanity validation envelope.

Coordinate Reference System:
- CRS: EPSG:4326 (WGS84)
- Stored coordinate order: (latitude, longitude)
- Geometry coordinate order: (x, y) = (longitude, latitude)

Note:
This is a practical operational bounding box used for coarse querying and coordinate
sanity validation. It may include surrounding sea and must not be represented as an
official, legal, terrestrial, DS, or GN administrative boundary.
"""

from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Any, Optional, Tuple, Union
import shapely.geometry as sg


@dataclass(frozen=True)
class OperationalBBox:
    """
    Immutable representation of the operational geographic bounding box.
    Coordinates are in EPSG:4326 degrees.
    """
    min_lat: float
    max_lat: float
    min_lon: float
    max_lon: float

    def __post_init__(self):
        # Validate types
        for field_name in ("min_lat", "max_lat", "min_lon", "max_lon"):
            val = getattr(self, field_name)
            if isinstance(val, bool) or not isinstance(val, (int, float)):
                raise TypeError(
                    f"Operational bounding box field '{field_name}' must be numeric (int or float), got {type(val).__name__}."
                )

        # Validate coordinate logical constraints
        if self.min_lat >= self.max_lat:
            raise ValueError(
                f"Invalid operational bounding box: min_lat ({self.min_lat}) must be strictly less than max_lat ({self.max_lat})."
            )
        if self.min_lon >= self.max_lon:
            raise ValueError(
                f"Invalid operational bounding box: min_lon ({self.min_lon}) must be strictly less than max_lon ({self.max_lon})."
            )

    def as_dict(self) -> Dict[str, float]:
        return {
            "min_lat": self.min_lat,
            "max_lat": self.max_lat,
            "min_lon": self.min_lon,
            "max_lon": self.max_lon
        }

    def __str__(self) -> str:
        return (
            f"OperationalBBox(lat=[{self.min_lat}, {self.max_lat}], "
            f"lon=[{self.min_lon}, {self.max_lon}])"
        )


def load_operational_bbox(
    config: Dict[str, Any],
    config_path: Optional[Union[str, Path]] = None,
    logger=None
) -> OperationalBBox:
    """
    Loads and validates the operational bounding box from configuration dictionary.

    Authoritative source: config['sri_lanka_operational_bbox']
    Fallback (deprecated): config['spatial']['bounding_box']

    Raises:
        ValueError / KeyError: If required configuration is missing, malformed, or invalid.
        Never silently substitutes fallback coordinate values.
    """
    bbox_dict = None
    source_key = None

    if "sri_lanka_operational_bbox" in config:
        bbox_dict = config["sri_lanka_operational_bbox"]
        source_key = "sri_lanka_operational_bbox"
    elif "spatial" in config and isinstance(config["spatial"], dict) and "bounding_box" in config["spatial"]:
        bbox_dict = config["spatial"]["bounding_box"]
        source_key = "spatial.bounding_box (deprecated)"
        if logger:
            logger.warning(
                "Loading bounding box from deprecated 'spatial.bounding_box'. "
                "Please migrate configuration to authoritative 'sri_lanka_operational_bbox'."
            )

    if not bbox_dict or not isinstance(bbox_dict, dict):
        raise KeyError(
            f"Operational bounding box configuration missing or invalid in config. "
            f"Expected section 'sri_lanka_operational_bbox' in configuration."
        )

    required_keys = ("min_lat", "max_lat", "min_lon", "max_lon")
    missing_keys = [k for k in required_keys if k not in bbox_dict]
    if missing_keys:
        raise KeyError(
            f"Operational bounding box section '{source_key}' missing required keys: {missing_keys}"
        )

    # Validate numeric values
    parsed_values = {}
    for k in required_keys:
        raw_val = bbox_dict[k]
        if isinstance(raw_val, bool) or not isinstance(raw_val, (int, float)):
            raise TypeError(
                f"Operational bounding box parameter '{k}' must be numeric (int or float), got {type(raw_val).__name__} ({raw_val!r})."
            )
        parsed_values[k] = float(raw_val)

    bbox = OperationalBBox(
        min_lat=parsed_values["min_lat"],
        max_lat=parsed_values["max_lat"],
        min_lon=parsed_values["min_lon"],
        max_lon=parsed_values["max_lon"]
    )

    if logger:
        path_str = f" from '{config_path}'" if config_path else ""
        logger.info(f"Loaded operational bounding box{path_str} [{source_key}]: {bbox}")

    return bbox


def is_within_operational_bbox(
    latitude: float,
    longitude: float,
    bbox: OperationalBBox
) -> bool:
    """
    Checks if coordinates lie within the operational bounding box using inclusive boundaries.

    min_lat <= latitude <= max_lat
    min_lon <= longitude <= max_lon
    """
    if latitude is None or longitude is None:
        return False
    return (
        bbox.min_lat <= latitude <= bbox.max_lat
        and bbox.min_lon <= longitude <= bbox.max_lon
    )


def validate_coordinates(
    latitude: float,
    longitude: float,
    bbox: OperationalBBox
) -> Tuple[bool, Optional[str]]:
    """
    Performs inclusive coordinate sanity validation against the operational bounding box.
    Preserves source coordinates exactly — never clamps, swaps, or alters values.

    Returns:
        (is_valid, diagnostic_message)
    """
    if latitude is None or longitude is None:
        return False, "Coordinates contain null/missing values (latitude or longitude is None)."

    try:
        lat_f = float(latitude)
        lon_f = float(longitude)
    except (ValueError, TypeError) as e:
        return False, f"Coordinates could not be converted to float: lat={latitude!r}, lon={longitude!r}. Error: {e}"

    if is_within_operational_bbox(lat_f, lon_f, bbox):
        return True, None

    # Determine specific diagnostics for failure
    reasons = []
    # Check for likely lat/lon reversal
    if (bbox.min_lon <= lat_f <= bbox.max_lon) and (bbox.min_lat <= lon_f <= bbox.max_lat):
        reasons.append(
            f"Likely latitude/longitude reversal detected: latitude {lat_f} falls within longitude bounds "
            f"[{bbox.min_lon}, {bbox.max_lon}], and longitude {lon_f} falls within latitude bounds "
            f"[{bbox.min_lat}, {bbox.max_lat}]."
        )
    else:
        if lat_f < bbox.min_lat or lat_f > bbox.max_lat:
            reasons.append(
                f"Latitude {lat_f} is outside latitude envelope [{bbox.min_lat}, {bbox.max_lat}]."
            )
        if lon_f < bbox.min_lon or lon_f > bbox.max_lon:
            reasons.append(
                f"Longitude {lon_f} is outside longitude envelope [{bbox.min_lon}, {bbox.max_lon}]."
            )

    diagnostic = (
        f"Coordinates ({lat_f}, {lon_f}) fall outside the configured Sri Lanka operational bounding box "
        f"[{bbox.min_lat} to {bbox.max_lat} N, {bbox.min_lon} to {bbox.max_lon} E]; "
        f"possible latitude/longitude reversal, invalid CRS, geocoding error, or source-data error. "
        f"Specific diagnostic: {' '.join(reasons)}"
    )
    return False, diagnostic


def create_point_geometry(latitude: float, longitude: float) -> sg.Point:
    """
    Constructs a Shapely Point geometry in (x, y) = (longitude, latitude) order
    as standard for GIS geometry coordinates in EPSG:4326.
    """
    return sg.Point(float(longitude), float(latitude))
