import time
from typing import Dict, Any, Optional
import requests

from src.cache_manager import CacheManager
from config.field_masks import PLACES_NEARBY_SEARCH_MASK, PLACES_BUS_STATION_MASK


class GooglePlacesClient:
    """
    Client for Google Places API (New) using official REST endpoints.
    Enforces cost-control field masking, caching, and rate limiting with exponential backoff.
    """

    def __init__(
        self,
        api_key: str,
        cache_manager: CacheManager,
        logger,
        nearby_url: str = "https://places.googleapis.com/v1/places:searchNearby",
        text_search_url: str = "https://places.googleapis.com/v1/places:searchText",
        request_delay_seconds: float = 1.0,
        max_retries: int = 3,
        retry_backoff_factor: float = 2.0,
        *,
        strict: bool = False,
    ):
        self.api_key = api_key
        self.cache_manager = cache_manager
        self.logger = logger
        self.nearby_url = nearby_url
        self.text_search_url = text_search_url
        self.request_delay_seconds = request_delay_seconds
        self.max_retries = max_retries
        self.retry_backoff_factor = retry_backoff_factor
        self.strict = strict

        self.live_request_count = 0
        self.cache_hit_count = 0
        self.failed_request_count = 0

    def search_nearby(
        self,
        town_id: str,
        category: str,
        lat: float,
        lon: float,
        radius_m: float,
        included_type: str,
        field_mask: str = PLACES_NEARBY_SEARCH_MASK,
        resume: bool = True
    ) -> Dict[str, Any]:
        """
        Executes a Nearby Search request for SMEs within specified town circle.
        Checks cache first if resume=True.
        """
        if resume and self.cache_manager.has_google_places_cache(town_id, category):
            self.logger.info(f"CACHE HIT: Google Places for Town={town_id}, Category={category}")
            self.cache_hit_count += 1
            return self.cache_manager.load_google_places_cache(town_id, category)

        if not self.api_key:
            raise ValueError("GOOGLE_MAPS_API_KEY environment variable is missing or empty.")

        headers = {
            "Content-Type": "application/json",
            "X-Goog-Api-Key": self.api_key,
            "X-Goog-FieldMask": field_mask
        }

        payload = {
            "includedTypes": [included_type],
            "maxResultCount": 20,
            "locationRestriction": {
                "circle": {
                    "center": {
                        "latitude": lat,
                        "longitude": lon
                    },
                    "radius": min(radius_m, 50000.0)  # API max limit is 50,000 meters
                }
            }
        }

        self.logger.info(f"LIVE API REQUEST: Google Places Nearby Search for Town={town_id}, Category={category}, Type={included_type}")
        
        all_places = []
        page_count = 1
        max_pages = 3

        response_data = self._make_post_request(self.nearby_url, headers, payload)
        self.live_request_count += 1
        
        places = response_data.get("places", [])
        all_places.extend(places)
        next_page_token = response_data.get("nextPageToken")

        while next_page_token and page_count < max_pages:
            page_count += 1
            self.logger.info(f"Fetching page {page_count} for Town={town_id}, Category={category} using nextPageToken...")
            time.sleep(2.0)  # Wait for page token activation
            
            page_payload = {**payload, "pageToken": next_page_token}
            try:
                page_response = self._make_post_request(self.nearby_url, headers, page_payload)
                self.live_request_count += 1
                new_places = page_response.get("places", [])
                all_places.extend(new_places)
                next_page_token = page_response.get("nextPageToken")
            except Exception as e:
                if self.strict:
                    raise
                self.logger.warning(f"Pagination request failed for page {page_count}: {e}")
                break

        consolidated_data = {"places": all_places}

        # Save to cache immediately
        self.cache_manager.save_google_places_cache(town_id, category, consolidated_data)
        
        time.sleep(self.request_delay_seconds)
        return consolidated_data

    def search_bus_stations(
        self,
        town_id: str,
        lat: float,
        lon: float,
        radius_m: float,
        field_mask: str = PLACES_BUS_STATION_MASK,
        resume: bool = True
    ) -> Dict[str, Any]:
        """
        Executes town-level search for bus stations.
        First attempts includedType="bus_station". If results are empty, falls back to "transit_station".
        """
        if resume and self.cache_manager.has_bus_station_cache(town_id):
            self.logger.info(f"CACHE HIT: Bus Station Search for Town={town_id}")
            self.cache_hit_count += 1
            return self.cache_manager.load_bus_station_cache(town_id)

        if not self.api_key:
            raise ValueError("GOOGLE_MAPS_API_KEY environment variable is missing or empty.")

        headers = {
            "Content-Type": "application/json",
            "X-Goog-Api-Key": self.api_key,
            "X-Goog-FieldMask": field_mask
        }

        # Step 1: Search for bus_station
        payload = {
            "includedTypes": ["bus_station"],
            "maxResultCount": 20,
            "locationRestriction": {
                "circle": {
                    "center": {"latitude": lat, "longitude": lon},
                    "radius": min(radius_m, 50000.0)
                }
            }
        }

        self.logger.info(f"LIVE API REQUEST: Bus Station Search (bus_station) for Town={town_id}")
        response_data = self._make_post_request(self.nearby_url, headers, payload)

        # Fallback to transit_station if no bus stations found
        places = response_data.get("places", [])
        if not places:
            self.logger.info(f"No bus_station found for Town={town_id}. Falling back to transit_station.")
            payload["includedTypes"] = ["transit_station"]
            response_data = self._make_post_request(self.nearby_url, headers, payload)

        # Cache result
        self.cache_manager.save_bus_station_cache(town_id, response_data)
        self.live_request_count += 1
        
        time.sleep(self.request_delay_seconds)
        return response_data

    def _make_post_request(self, url: str, headers: Dict[str, str], payload: Dict[str, Any]) -> Dict[str, Any]:
        """Sends POST request with exponential retry/backoff for transient errors."""
        retry_count = 0
        backoff = 1.0

        while retry_count <= self.max_retries:
            try:
                res = requests.post(url, headers=headers, json=payload, timeout=30)
                if res.status_code == 200:
                    return res.json()

                # Handle transient retryable status codes
                if res.status_code in (429, 500, 502, 503, 504):
                    self.logger.warning(
                        f"Transient error HTTP {res.status_code}: {res.text}. "
                        f"Retrying in {backoff:.1f}s (Attempt {retry_count + 1}/{self.max_retries})..."
                    )
                    time.sleep(backoff)
                    backoff *= self.retry_backoff_factor
                    retry_count += 1
                    continue
                else:
                    self.logger.error(f"HTTP Error {res.status_code}: {res.text}")
                    self.failed_request_count += 1
                    res.raise_for_status()

            except requests.RequestException as e:
                self.logger.warning(f"Request Exception: {e}. Retrying in {backoff:.1f}s...")
                time.sleep(backoff)
                backoff *= self.retry_backoff_factor
                retry_count += 1

        self.failed_request_count += 1
        raise RuntimeError(f"API request failed after {self.max_retries} attempts.")
