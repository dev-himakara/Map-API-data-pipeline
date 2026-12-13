from datetime import datetime
import time
from typing import Dict, Any, List, Optional, Sequence, Union
import requests

from src.cache_manager import CacheManager
from config.field_masks import PLACES_NEARBY_SEARCH_MASK, PLACES_BUS_STATION_MASK


class PlacesRequestBudgetExceeded(RuntimeError):
    """The configured Places request budget cannot cover the next operation."""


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
        max_total_requests_per_run: Optional[int] = None,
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
        self.max_total_requests_per_run = max_total_requests_per_run
        self.strict = strict

        self.live_request_count = 0
        self.cache_hit_count = 0
        self.failed_request_count = 0

    def has_budget_remaining(self) -> bool:
        """Returns True if live request count is below the configured per-run ceiling."""
        if self.max_total_requests_per_run is None:
            return True
        return self.live_request_count < self.max_total_requests_per_run

    def require_request_budget(self, minimum_requests: int = 1) -> None:
        limit = self.max_total_requests_per_run
        if limit is not None and minimum_requests > limit - self.live_request_count:
            raise PlacesRequestBudgetExceeded(
                f"Google Places request budget is {limit}. "
                f"Used {self.live_request_count}. At least {minimum_requests} more required."
            )

    @staticmethod
    def _resolve_included_types(
        included_type: Optional[Union[str, Sequence[str]]],
        included_types: Optional[Sequence[str]],
    ) -> List[str]:
        if included_types:
            resolved = [str(t).strip() for t in included_types if str(t).strip()]
        elif isinstance(included_type, (list, tuple, set)):
            resolved = [str(t).strip() for t in included_type if str(t).strip()]
        elif included_type:
            resolved = [str(included_type).strip()]
        else:
            resolved = []

        if not resolved:
            raise ValueError("At least one Google Places included type must be specified.")
        return resolved

    def search_nearby(
        self,
        town_id: str,
        category: str,
        lat: float,
        lon: float,
        radius_m: float,
        included_type: Optional[Union[str, Sequence[str]]] = None,
        included_types: Optional[Sequence[str]] = None,
        excluded_types: Optional[Sequence[str]] = None,
        field_mask: str = PLACES_NEARBY_SEARCH_MASK,
        resume: bool = True,
        tile_id: Optional[str] = None,
        max_results_per_request: int = 20,
        max_pages: int = 3,
    ) -> Dict[str, Any]:
        """
        Executes a Nearby Search request for SMEs within specified circle.
        Supports multiple `includedTypes`, optional `excludedTypes`, and tiled caching (`tile_id`).
        Checks cache first if resume=True.
        """
        if resume and self.cache_manager.has_google_places_cache(town_id, category, tile_id=tile_id):
            tile_label = f", Tile={tile_id}" if tile_id else ""
            self.logger.info(f"CACHE HIT: Google Places for Town={town_id}, Category={category}{tile_label}")
            self.cache_hit_count += 1
            return self.cache_manager.load_google_places_cache(town_id, category, tile_id=tile_id)

        if not self.api_key:
            raise ValueError("GOOGLE_MAPS_API_KEY environment variable is missing or empty.")

        self.require_request_budget()
        resolved_included = self._resolve_included_types(included_type, included_types)
        resolved_excluded = [str(t).strip() for t in (excluded_types or []) if str(t).strip()]

        headers = {
            "Content-Type": "application/json",
            "X-Goog-Api-Key": self.api_key,
            "X-Goog-FieldMask": field_mask
        }

        payload: Dict[str, Any] = {
            "includedTypes": resolved_included,
            "maxResultCount": max_results_per_request,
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
        if resolved_excluded:
            payload["excludedTypes"] = resolved_excluded

        tile_label = f", Tile={tile_id}" if tile_id else ""
        self.logger.info(
            f"LIVE API REQUEST: Google Places Nearby Search for Town={town_id}, "
            f"Category={category}{tile_label}, Types={resolved_included}"
        )

        all_places: List[Dict[str, Any]] = []
        page_count = 1

        response_data = self._make_post_request(self.nearby_url, headers, payload)
        places = response_data.get("places", [])
        all_places.extend(places)
        next_page_token = response_data.get("nextPageToken")

        while next_page_token and page_count < max_pages:
            if not self.has_budget_remaining():
                if self.strict:
                    self.require_request_budget()
                self.logger.warning(
                    f"Stopping pagination early for Town={town_id}, Category={category}: "
                    f"reached max_total_requests_per_run={self.max_total_requests_per_run}."
                )
                break
            page_count += 1
            self.logger.info(f"Fetching page {page_count} for Town={town_id}, Category={category} using nextPageToken...")
            time.sleep(2.0)  # Wait for page token activation

            page_payload = {**payload, "pageToken": next_page_token}
            try:
                page_response = self._make_post_request(self.nearby_url, headers, page_payload)
                new_places = page_response.get("places", [])
                all_places.extend(new_places)
                next_page_token = page_response.get("nextPageToken")
            except Exception as e:
                if self.strict:
                    raise
                self.logger.warning(f"Pagination request failed for page {page_count}: {e}")
                break

        consolidated_data: Dict[str, Any] = {
            "places": all_places,
            "truncated": bool(next_page_token),
            "extraction_at": datetime.now().isoformat(),
        }

        # Save to cache immediately
        self.cache_manager.save_google_places_cache(town_id, category, consolidated_data, tile_id=tile_id)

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
        
        time.sleep(self.request_delay_seconds)
        return response_data

    def _make_post_request(self, url: str, headers: Dict[str, str], payload: Dict[str, Any]) -> Dict[str, Any]:
        """Sends POST request with exponential retry/backoff for transient errors."""
        retry_count = 0
        backoff = 1.0

        while retry_count <= self.max_retries:
            self.require_request_budget()
            self.live_request_count += 1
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
