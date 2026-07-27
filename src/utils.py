import logging
import math
from pathlib import Path
from typing import Union


def setup_logger(name: str = "sme_collector", log_file: Union[str, Path] = "logs/collection.log", level: int = logging.INFO) -> logging.Logger:
    """Configures logging to both console and log file."""
    logger = logging.getLogger(name)
    logger.setLevel(level)

    if logger.handlers:
        return logger

    # Ensure log directory exists
    log_path = Path(log_file)
    log_path.parent.mkdir(parents=True, exist_ok=True)

    # Formatter
    formatter = logging.Formatter(
        "[%(asctime)s] [%(levelname)s] [%(name)s]: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S"
    )

    # Console Handler
    ch = logging.StreamHandler()
    ch.setLevel(level)
    ch.setFormatter(formatter)
    logger.addHandler(ch)

    # File Handler
    fh = logging.FileHandler(log_path, encoding="utf-8")
    fh.setLevel(level)
    fh.setFormatter(formatter)
    logger.addHandler(fh)

    return logger


def haversine_distance(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """
    Calculates the great-circle distance between two points on the Earth
    using the Haversine formula.

    Returns:
        Distance in meters.
    """
    R = 6371000.0  # Earth's radius in meters

    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    delta_phi = math.radians(lat2 - lat1)
    delta_lambda = math.radians(lon2 - lon1)

    a = (math.sin(delta_phi / 2.0) ** 2 +
         math.cos(phi1) * math.cos(phi2) * (math.sin(delta_lambda / 2.0) ** 2))
    
    c = 2.0 * math.atan2(math.sqrt(a), math.sqrt(1.0 - a))

    return R * c


def generate_case_id(district_code: str, town_code: str, category_code: str, sequential_number: int) -> str:
    """
    Formats Case_ID according to specified pattern: {DistrictCode}-{TownCode}-{CategoryCode}-{SequentialNumber}
    Example: GAL-HIK-ACC-001
    """
    d_code = (district_code or "UNK")[:3].upper()
    t_code = (town_code or "UNK")[:3].upper()
    c_code = (category_code or "SME")[:3].upper()
    return f"{d_code}-{t_code}-{c_code}-{sequential_number:03d}"
