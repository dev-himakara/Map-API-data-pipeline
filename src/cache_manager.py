import json
from pathlib import Path
from typing import Optional, Dict, Any, List


class CacheManager:
    """Manages file-system based caching of Google Places and OSM Overpass API responses."""

    def __init__(self, cache_dir: Path = Path("cache")):
        self.cache_dir = cache_dir
        self.google_places_dir = self.cache_dir / "google_places"
        self.osm_roads_dir = self.cache_dir / "osm_roads"

        self.google_places_dir.mkdir(parents=True, exist_ok=True)
        self.osm_roads_dir.mkdir(parents=True, exist_ok=True)

    # ------------------ GOOGLE PLACES CACHE ------------------

    def _get_places_dir(self, town_id: str, category: str) -> Path:
        category_clean = category.replace("/", "_").replace(" ", "_")
        target_dir = self.google_places_dir / town_id / category_clean
        target_dir.mkdir(parents=True, exist_ok=True)
        return target_dir

    def _get_places_path(self, town_id: str, category: str, tile_id: Optional[str] = None) -> Path:
        target_dir = self._get_places_dir(town_id, category)
        filename = f"raw_nearby_response_{tile_id}.json" if tile_id else "raw_nearby_response.json"
        return target_dir / filename

    def has_google_places_cache(self, town_id: str, category: str, tile_id: Optional[str] = None) -> bool:
        return self._get_places_path(town_id, category, tile_id=tile_id).exists()

    def save_google_places_cache(
        self, town_id: str, category: str, data: Dict[str, Any], tile_id: Optional[str] = None
    ) -> Path:
        path = self._get_places_path(town_id, category, tile_id=tile_id)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
        return path

    def load_google_places_cache(
        self, town_id: str, category: str, tile_id: Optional[str] = None
    ) -> Optional[Dict[str, Any]]:
        path = self._get_places_path(town_id, category, tile_id=tile_id)
        if not path.exists():
            return None
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)

    def load_google_places_sub_caches(self, town_id: str, category: str) -> List[Dict[str, Any]]:
        """Loads any subdivided tile caches (`raw_nearby_response_sub_*.json`) in sorted order."""
        target_dir = self._get_places_dir(town_id, category)
        results: List[Dict[str, Any]] = []
        for path in sorted(target_dir.glob("raw_nearby_response_sub_*.json")):
            with open(path, "r", encoding="utf-8") as f:
                results.append(json.load(f))
        return results

    # ------------------ BUS STATION CACHE ------------------

    def _get_bus_station_path(self, town_id: str) -> Path:
        target_dir = self.google_places_dir / town_id / "bus_stations"
        target_dir.mkdir(parents=True, exist_ok=True)
        return target_dir / "bus_station_response.json"

    def has_bus_station_cache(self, town_id: str) -> bool:
        return self._get_bus_station_path(town_id).exists()

    def save_bus_station_cache(self, town_id: str, data: Dict[str, Any]) -> Path:
        path = self._get_bus_station_path(town_id)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
        return path

    def load_bus_station_cache(self, town_id: str) -> Optional[Dict[str, Any]]:
        path = self._get_bus_station_path(town_id)
        if not path.exists():
            return None
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)

    # ------------------ OSM ROADS CACHE ------------------

    def _get_osm_path(self, town_id: str) -> Path:
        target_dir = self.osm_roads_dir / town_id
        target_dir.mkdir(parents=True, exist_ok=True)
        return target_dir / "overpass_roads.json"

    def has_osm_roads_cache(self, town_id: str) -> bool:
        return self._get_osm_path(town_id).exists()

    def save_osm_roads_cache(self, town_id: str, data: Dict[str, Any]) -> Path:
        path = self._get_osm_path(town_id)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
        return path

    def load_osm_roads_cache(self, town_id: str) -> Optional[Dict[str, Any]]:
        path = self._get_osm_path(town_id)
        if not path.exists():
            return None
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
