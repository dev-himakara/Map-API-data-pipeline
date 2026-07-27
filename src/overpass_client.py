import time
from typing import Dict, Any
import requests

from src.cache_manager import CacheManager


class OverpassClient:
    """
    Client for OpenStreetMap Overpass API.
    Queries highway=trunk, primary, secondary roads near town center once per town.
    """

    def __init__(
        self,
        cache_manager: CacheManager,
        logger,
        overpass_url: str = "https://overpass-api.de/api/interpreter",
        request_delay_seconds: float = 2.0,
        timeout_seconds: int = 60,
        max_retries: int = 3
    ):
        self.cache_manager = cache_manager
        self.logger = logger
        self.overpass_url = overpass_url
        self.request_delay_seconds = request_delay_seconds
        self.timeout_seconds = timeout_seconds
        self.max_retries = max_retries

        self.live_request_count = 0
        self.cache_hit_count = 0
        self.failed_request_count = 0

    def fetch_town_roads(
        self,
        town_id: str,
        lat: float,
        lon: float,
        radius_m: float,
        highway_types: list = None,
        resume: bool = True
    ) -> Dict[str, Any]:
        """
        Fetches main road geometries within radius_m of town coordinates.
        Checks cache first if resume=True.
        """
        if resume and self.cache_manager.has_osm_roads_cache(town_id):
            self.logger.info(f"CACHE HIT: OSM Roads for Town={town_id}")
            self.cache_hit_count += 1
            return self.cache_manager.load_osm_roads_cache(town_id)

        highway_regex = "|".join(highway_types or ["trunk", "primary", "secondary"])
        
        # Overpass QL Query
        query = f"""
        [out:json][timeout:{self.timeout_seconds}];
        (
          way["highway"~"{highway_regex}"](around:{int(radius_m)},{lat},{lon});
        );
        out body;
        >;
        out skel qt;
        """

        self.logger.info(f"LIVE API REQUEST: OSM Overpass API for Town={town_id} (Radius={radius_m}m)")
        
        retry_count = 0
        backoff = 3.0

        while retry_count <= self.max_retries:
            try:
                res = requests.post(
                    self.overpass_url,
                    data={"data": query},
                    headers={"User-Agent": "TourismSMEDataCollector/1.0 (Undergraduate Research Project)"},
                    timeout=self.timeout_seconds
                )
                if res.status_code == 200:
                    data = res.json()
                    self.cache_manager.save_osm_roads_cache(town_id, data)
                    self.live_request_count += 1
                    time.sleep(self.request_delay_seconds)
                    return data
                
                if res.status_code in (429, 500, 502, 503, 504):
                    self.logger.warning(f"Overpass transient error HTTP {res.status_code}. Retrying in {backoff:.1f}s...")
                    time.sleep(backoff)
                    backoff *= 2.0
                    retry_count += 1
                    continue
                else:
                    self.logger.error(f"Overpass HTTP Error {res.status_code}: {res.text}")
                    self.failed_request_count += 1
                    res.raise_for_status()

            except requests.RequestException as e:
                self.logger.warning(f"Overpass Exception: {e}. Retrying in {backoff:.1f}s...")
                time.sleep(backoff)
                backoff *= 2.0
                retry_count += 1

        self.failed_request_count += 1
        self.logger.error(f"Overpass query failed for Town={town_id} after {self.max_retries} attempts.")
        empty_data = {"elements": []}
        self.cache_manager.save_osm_roads_cache(town_id, empty_data)
        return empty_data
