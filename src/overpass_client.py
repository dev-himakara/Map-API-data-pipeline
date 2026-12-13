import random
import time
from typing import Dict, Any, List, Optional
import requests

from src.cache_manager import CacheManager


class OverpassClient:
    """
    Client for OpenStreetMap Overpass API.
    Handles custom Overpass QL queries, response caching, retry limits, and fallback endpoint rotation.
    """

    def __init__(
        self,
        cache_manager: CacheManager,
        logger,
        overpass_url: str = "https://overpass-api.de/api/interpreter",
        fallback_urls: Optional[List[str]] = None,
        request_delay_seconds: float = 2.0,
        timeout_seconds: int = 90,
        max_retries: int = 3,
        *,
        strict: bool = False,
    ):
        self.cache_manager = cache_manager
        self.logger = logger
        self.overpass_url = overpass_url
        default_fallbacks = [
            "https://overpass.kumi.systems/api/interpreter",
            "https://overpass.private.coffee/api/interpreter"
        ]
        self.endpoints = [overpass_url] + [f for f in (fallback_urls or default_fallbacks) if f != overpass_url]
        self.request_delay_seconds = request_delay_seconds
        self.timeout_seconds = timeout_seconds
        self.max_retries = max_retries
        self.strict = strict

        self.live_request_count = 0
        self.cache_hit_count = 0
        self.failed_request_count = 0

    def query_overpass(
        self,
        cache_key: str,
        query: str,
        resume: bool = True
    ) -> Dict[str, Any]:
        """
        Executes a custom Overpass QL query string and handles caching, exponential backoff, and endpoint rotation.
        """
        if resume and self.cache_manager.has_osm_roads_cache(cache_key):
            self.logger.info(f"CACHE HIT: OSM Overpass for Key={cache_key}")
            self.cache_hit_count += 1
            return self.cache_manager.load_osm_roads_cache(cache_key)

        self.logger.info(f"LIVE OVERPASS API REQUEST: Key={cache_key}")

        for attempt in range(self.max_retries):
            for endpoint in self.endpoints:
                try:
                    self.logger.info(f"Trying Overpass endpoint: {endpoint} (Attempt {attempt + 1}/{self.max_retries})")
                    res = requests.post(
                        endpoint,
                        data={"data": query},
                        headers={"User-Agent": "TourismSMEDataCollector/1.0 (Undergraduate Research Project)"},
                        timeout=self.timeout_seconds
                    )
                    if res.status_code == 200:
                        data = res.json()
                        if self.strict and isinstance(data, dict) and data.get("remark"):
                            self.logger.warning("Overpass reported an incomplete query response.")
                            continue
                        if isinstance(data, dict) and "elements" in data:
                            self.cache_manager.save_osm_roads_cache(cache_key, data)
                            self.live_request_count += 1
                            time.sleep(self.request_delay_seconds)
                            return data
                        self.logger.warning(f"Overpass endpoint {endpoint} returned unexpected JSON payload.")
                    else:
                        self.logger.warning(f"Overpass endpoint {endpoint} returned HTTP {res.status_code}.")

                except (requests.RequestException, ValueError) as e:
                    self.logger.warning(f"Overpass endpoint {endpoint} failed/timed out: {e}")

                time.sleep(1.0)

            if attempt < self.max_retries - 1:
                backoff_s = min(3.0 * (2 ** attempt) + random.uniform(0.0, 1.5), 30.0)
                self.logger.info(f"Waiting {backoff_s:.1f}s before next Overpass retry attempt...")
                time.sleep(backoff_s)

        self.failed_request_count += 1
        self.logger.error(f"All Overpass endpoints failed for Key={cache_key}.")
        if self.strict:
            raise RuntimeError(f"Overpass collection failed for {cache_key}.")
        empty_data = {"elements": []}
        return empty_data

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
        Fetches main road geometries within radius_m of coordinates.
        """
        highway_regex = "|".join(highway_types or ["trunk", "primary", "secondary"])
        query = f"""
        [out:json][timeout:{self.timeout_seconds}];
        (
          way["highway"~"{highway_regex}"](around:{int(radius_m)},{lat},{lon});
        );
        out body;
        >;
        out skel qt;
        """
        return self.query_overpass(town_id, query, resume=resume)
