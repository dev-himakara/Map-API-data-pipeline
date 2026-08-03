import time
import json
import hashlib
from pathlib import Path
from datetime import datetime
from typing import Dict, Any, List, Optional
import requests
import yaml


class OSMHarvestClient:
    """
    Client for acquiring OpenStreetMap (OSM) POIs via Overpass API or local extract.
    Handles location-bounded queries, geometry conversion tracking, ODbL license provenance,
    and 90-day caching TTL.
    """

    def __init__(
        self,
        config_path: Path = Path("config/osm_poi_taxonomy.yaml"),
        cache_dir: Path = Path("cache/osm_pois"),
        logger = None
    ):
        self.config_path = config_path
        self.cache_dir = cache_dir
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.logger = logger

        with open(config_path, "r", encoding="utf-8") as f:
            self.config = yaml.safe_load(f)

        self.acq_cfg = self.config.get("acquisition", {})
        self.attr_cfg = self.config.get("attribution", {})
        self.taxonomy_cfg = self.config.get("taxonomy", {})

        self.overpass_url = self.acq_cfg.get("overpass_endpoint", "https://overpass-api.de/api/interpreter")
        self.endpoints = [self.overpass_url] + self.acq_cfg.get("fallback_endpoints", [])
        self.timeout = self.acq_cfg.get("timeout_seconds", 60)
        self.buffer_m = self.acq_cfg.get("location_buffer_m", 2000)
        self.cache_enabled = self.acq_cfg.get("cache_enabled", True)
        self.cache_max_age_days = self.acq_cfg.get("cache_max_age_days", 90)
        self.max_retries = self.acq_cfg.get("max_retries", 3)
        self.request_delay = self.acq_cfg.get("request_delay_seconds", 2.0)
        self.user_agent = self.acq_cfg.get("user_agent", "TourismSMEDataCollector/1.0")

        self.live_request_count = 0
        self.cache_hit_count = 0
        self.failed_request_count = 0

    def build_overpass_query(self, lat: float, lon: float, radius_m: float) -> str:
        """Constructs an optimized Overpass QL query covering all taxonomy features within radius_m."""
        search_radius = int(radius_m)

        # Build key -> set of values mapping
        key_vals: Dict[str, set] = {}
        wildcard_keys: set = set()

        for group, subtypes in self.taxonomy_cfg.items():
            for st_name, st_spec in subtypes.items():
                keys = st_spec.get("keys", {})
                for k, vals in keys.items():
                    if k not in key_vals:
                        key_vals[k] = set()
                    key_vals[k].update(vals)

                wks = st_spec.get("wildcard_keys", [])
                wildcard_keys.update(wks)

        clauses = []
        for k, v_set in key_vals.items():
            if v_set:
                regex_pattern = "|".join(sorted(v_set))
                clauses.append(f'nwr["{k}"~"^({regex_pattern})$"](around:{search_radius},{lat},{lon});')

        for wk in wildcard_keys:
            clauses.append(f'nwr["{wk}"](around:{search_radius},{lat},{lon});')

        query_body = "\n  ".join(clauses)
        full_query = f"""[out:json][timeout:{self.timeout}];
(
  {query_body}
);
out body center qt;
"""
        return full_query

    def compute_query_hash(self, query_str: str) -> str:
        """Generates a deterministic SHA256 hash for an Overpass query."""
        return hashlib.sha256(query_str.encode("utf-8")).hexdigest()[:16]

    def _get_cache_path(self, town_id: str) -> Path:
        return self.cache_dir / f"{town_id}_osm_poi_raw.json"

    def is_cache_valid(self, cache_path: Path) -> bool:
        """Checks if local cache file exists and is within TTL."""
        if not cache_path.exists():
            return False
        
        try:
            mtime = datetime.fromtimestamp(cache_path.stat().st_mtime)
            age_days = (datetime.now() - mtime).days
            return age_days < self.cache_max_age_days
        except Exception:
            return False

    def harvest_location_osm(
        self,
        town_id: str,
        lat: float,
        lon: float,
        base_radius_m: float,
        force_refresh: bool = False,
        dry_run: bool = False,
        source_mode: str = "overpass"
    ) -> Dict[str, Any]:
        """
        Retrieves OSM POIs for a single location.
        Checks cache first if force_refresh=False.
        """
        total_radius_m = base_radius_m + self.buffer_m
        cache_path = self._get_cache_path(town_id)
        query_str = self.build_overpass_query(lat, lon, total_radius_m)
        query_hash = self.compute_query_hash(query_str)

        # 1. Check cache
        if not force_refresh and self.is_cache_valid(cache_path):
            if self.logger:
                self.logger.info(f"CACHE HIT: OSM POIs for Location={town_id} (Cache: {cache_path})")
            self.cache_hit_count += 1
            with open(cache_path, "r", encoding="utf-8") as f:
                cached_data = json.load(f)
                cached_data["cache_status"] = "cached"
                return cached_data

        # 2. Dry run preview
        if dry_run:
            if self.logger:
                self.logger.info(f"DRY RUN: Planned OSM Overpass query for {town_id} (Radius={total_radius_m:.0f}m, Hash={query_hash})")
            return {
                "elements": [],
                "query_hash": query_hash,
                "extraction_at": datetime.now().isoformat(),
                "extraction_source": source_mode,
                "cache_status": "dry_run"
            }

        # 3. Local extract mode
        if source_mode == "local_extract":
            local_path = Path(self.acq_cfg.get("local_extract_path", "input/sri_lanka_osm_extract.json"))
            if local_path.exists():
                if self.logger:
                    self.logger.info(f"LOCAL EXTRACT: Loading OSM data from {local_path} for Location={town_id}")
                with open(local_path, "r", encoding="utf-8") as f:
                    local_data = json.load(f)
                local_data["query_hash"] = query_hash
                local_data["extraction_at"] = datetime.now().isoformat()
                local_data["extraction_source"] = f"local_extract ({local_path.name})"
                local_data["cache_status"] = "local_extract"
                return local_data
            else:
                if self.logger:
                    self.logger.warning(f"Local extract file not found at {local_path}. Falling back to Overpass API.")

        # 4. Live Overpass API Query
        if self.logger:
            self.logger.info(f"LIVE OVERPASS REQUEST: Location={town_id}, Lat={lat}, Lon={lon}, Radius={total_radius_m:.0f}m")

        headers = {"User-Agent": self.user_agent}
        
        for endpoint in self.endpoints:
            retry_count = 0
            backoff = 2.0
            while retry_count < self.max_retries:
                try:
                    res = requests.post(
                        endpoint,
                        data={"data": query_str},
                        headers=headers,
                        timeout=self.timeout
                    )
                    if res.status_code == 200:
                        data = res.json()
                        data["query_hash"] = query_hash
                        data["extraction_at"] = datetime.now().isoformat()
                        data["extraction_source"] = endpoint
                        data["cache_status"] = "fresh"

                        # Save to local cache
                        with open(cache_path, "w", encoding="utf-8") as f:
                            json.dump(data, f, indent=2, ensure_ascii=False)

                        self.live_request_count += 1
                        time.sleep(self.request_delay)
                        return data

                    if self.logger:
                        self.logger.warning(f"Overpass endpoint {endpoint} returned HTTP {res.status_code}. Retrying in {backoff:.1f}s...")
                    time.sleep(backoff)
                    backoff *= 2.0
                    retry_count += 1

                except requests.RequestException as e:
                    if self.logger:
                        self.logger.warning(f"Overpass request failed on endpoint {endpoint}: {e}. Retrying in {backoff:.1f}s...")
                    time.sleep(backoff)
                    backoff *= 2.0
                    retry_count += 1

        self.failed_request_count += 1
        if self.logger:
            self.logger.error(f"All Overpass endpoints failed for Location={town_id}.")

        empty_fallback = {
            "elements": [],
            "query_hash": query_hash,
            "extraction_at": datetime.now().isoformat(),
            "extraction_source": "failed_api_call",
            "cache_status": "api_error"
        }
        return empty_fallback
