import math
from collections import Counter
from pathlib import Path
from datetime import datetime
from collections.abc import Callable
from typing import Dict, Any, List, Optional, Tuple
import pandas as pd
import geopandas as gpd
import shapely.geometry as sg
import pyproj

from src.google_places_client import GooglePlacesClient
from src.cache_manager import CacheManager
from src.business_classifier import BusinessClassifier


class GNBusinessCollector:
    """
    Part B: Business Data Collection (Google Maps, GN-Scoped).
    Queries businesses per GN division (with saturated-GN subdivision), filters and classifies
    records via BusinessClassifier, and assigns businesses via Point-in-Polygon (PIP)
    spatial join, snapping geocoding outliers to nearest GN division boundary with 'Snapped' flag.
    """

    def __init__(
        self,
        places_client: Optional[GooglePlacesClient],
        cache_manager: CacheManager,
        logger,
        projected_crs: str = "EPSG:5234",
        classifier: Optional[BusinessClassifier] = None,
        subdivision_trigger_count: int = 60,
        max_subdivision_depth: int = 1,
        max_results_per_request: int = 20,
        max_pages_per_query: int = 3,
    ):
        self.places_client = places_client
        self.cache_manager = cache_manager
        self.logger = logger
        self.projected_crs = projected_crs
        self.classifier = classifier or BusinessClassifier()
        self.subdivision_trigger_count = subdivision_trigger_count
        self.max_subdivision_depth = max_subdivision_depth
        self.max_results_per_request = max_results_per_request
        self.max_pages_per_query = max_pages_per_query

    def compute_gn_bounding_radius(self, gn_polygon: sg.base.BaseGeometry, rep_lon: float, rep_lat: float, buffer_m: float = 500.0) -> float:
        """
        Calculates search radius around representative point covering entire GN polygon + buffer.
        """
        # Transform rep_point and polygon to metric CRS for distance calculation
        transformer = pyproj.Transformer.from_crs("EPSG:4326", self.projected_crs, always_xy=True)
        rep_metric = sg.Point(transformer.transform(rep_lon, rep_lat))

        # Project polygon
        if isinstance(gn_polygon, sg.Polygon):
            coords = list(gn_polygon.exterior.coords)
        elif isinstance(gn_polygon, sg.MultiPolygon):
            coords = []
            for poly in gn_polygon.geoms:
                coords.extend(list(poly.exterior.coords))
        else:
            coords = list(gn_polygon.boundary.coords)

        max_dist_m = 0.0
        for cx, cy in coords:
            mx, my = transformer.transform(cx, cy)
            dist = rep_metric.distance(sg.Point(mx, my))
            if dist > max_dist_m:
                max_dist_m = dist

        radius_m = max_dist_m + buffer_m
        # API limit: min 1000m, max 50000m
        return min(max(radius_m, 1000.0), 50000.0)

    def _build_subdivision_circles(
        self, gn_polygon: sg.base.BaseGeometry, buffer_m: float = 250.0
    ) -> List[Tuple[float, float, float]]:
        """
        Splits a GN polygon into 2x2 quadrant cells and returns `(lat, lon, radius_m)`
        search circles for each cell that intersects the polygon.
        """
        minx, miny, maxx, maxy = gn_polygon.bounds
        midx = (minx + maxx) / 2.0
        midy = (miny + maxy) / 2.0

        quadrants = [
            sg.box(minx, miny, midx, midy),
            sg.box(midx, miny, maxx, midy),
            sg.box(minx, midy, midx, maxy),
            sg.box(midx, midy, maxx, maxy),
        ]

        circles: List[Tuple[float, float, float]] = []
        for quad in quadrants:
            inter = gn_polygon.intersection(quad)
            if inter.is_empty:
                continue
            rep_pt = inter.representative_point()
            # Ensure geometry passed to bounding radius is Polygon/MultiPolygon if possible
            target_geom = inter
            if isinstance(inter, sg.GeometryCollection):
                polys = [g for g in inter.geoms if isinstance(g, (sg.Polygon, sg.MultiPolygon))]
                if not polys:
                    continue
                target_geom = polys[0] if len(polys) == 1 else sg.MultiPolygon(polys)
            elif not isinstance(inter, (sg.Polygon, sg.MultiPolygon)):
                continue

            sub_radius = self.compute_gn_bounding_radius(target_geom, rep_pt.x, rep_pt.y, buffer_m=buffer_m)
            circles.append((rep_pt.y, rep_pt.x, sub_radius))

        return circles

    @staticmethod
    def _extract_query_spec(q: Any) -> Tuple[str, List[str], List[str]]:
        """Extracts `(category_name, included_types, excluded_types)` from a query object or dict."""
        if hasattr(q, "SME_Category"):
            cat_name = q.SME_Category
            if hasattr(q, "resolved_included_types"):
                inc_types = q.resolved_included_types()
            else:
                raw_inc = getattr(q, "Google_Included_Type", "lodging")
                inc_types = [raw_inc] if raw_inc else ["lodging"]
            exc_types = q.resolved_excluded_types() if hasattr(q, "resolved_excluded_types") else []
            return cat_name, inc_types, exc_types

        if isinstance(q, dict):
            cat_name = str(q.get("SME_Category", ""))
            raw_incs = q.get("Google_Included_Types")
            if isinstance(raw_incs, list) and raw_incs:
                inc_types = [str(t).strip() for t in raw_incs if str(t).strip()]
            else:
                raw_inc = str(q.get("Google_Included_Type", "lodging")).strip()
                inc_types = [raw_inc] if raw_inc else ["lodging"]
            raw_excs = q.get("Google_Excluded_Types") or []
            exc_types = [str(t).strip() for t in raw_excs if str(t).strip()]
            return cat_name, inc_types, exc_types

        cat_name = str(q)
        return cat_name, ["lodging"], []

    def _fetch_places_for_gn_category(
        self,
        gn_id: str,
        cat_name: str,
        geom: sg.base.BaseGeometry,
        rep_lat: float,
        rep_lon: float,
        radius_m: float,
        included_types: List[str],
        excluded_types: List[str],
        resume: bool,
    ) -> Tuple[List[Dict[str, Any]], str]:
        """
        Fetches Google Places for one `(GN, Category)` pair, subdividing into 2x2 tiles
        when the base query hits the API pagination ceiling (`subdivision_trigger_count` / `truncated`).
        """
        if resume and self.cache_manager.has_google_places_cache(gn_id, cat_name):
            res_data = self.cache_manager.load_google_places_cache(gn_id, cat_name) or {}
        elif self.places_client:
            res_data = self.places_client.search_nearby(
                town_id=gn_id,
                category=cat_name,
                lat=rep_lat,
                lon=rep_lon,
                radius_m=radius_m,
                included_type=included_types[0],
                included_types=included_types,
                excluded_types=excluded_types or None,
                resume=resume,
                max_results_per_request=self.max_results_per_request,
                max_pages=self.max_pages_per_query,
            ) or {}
        else:
            res_data = {"places": []}

        base_places = list(res_data.get("places", []))
        collection_time = res_data.get("extraction_at", datetime.now().isoformat())

        # Check existing subdivided caches when resuming
        sub_responses: List[Dict[str, Any]] = []
        if resume and hasattr(self.cache_manager, "load_google_places_sub_caches"):
            sub_responses = self.cache_manager.load_google_places_sub_caches(gn_id, cat_name)

        is_saturated = bool(res_data.get("truncated")) or (len(base_places) >= self.subdivision_trigger_count)
        if not sub_responses and is_saturated and self.max_subdivision_depth > 0 and self.places_client:
            has_budget = getattr(self.places_client, "has_budget_remaining", lambda: True)
            strict = getattr(self.places_client, "strict", False)
            if strict or has_budget():
                sub_circles = self._build_subdivision_circles(geom)
                if len(sub_circles) > 1:
                    self.logger.info(
                        f"Saturated query for GN={gn_id}, Category={cat_name} "
                        f"({len(base_places)} results, truncated={bool(res_data.get('truncated'))}); "
                        f"subdividing into {len(sub_circles)} tiles."
                    )
                    for idx, (sub_lat, sub_lon, sub_radius) in enumerate(sub_circles):
                        if not strict and not has_budget():
                            self.logger.warning(
                                f"Stopping subdivision for GN={gn_id}, Category={cat_name}: request budget exhausted."
                            )
                            break
                        tile_res = self.places_client.search_nearby(
                            town_id=gn_id,
                            category=cat_name,
                            lat=sub_lat,
                            lon=sub_lon,
                            radius_m=sub_radius,
                            included_type=included_types[0],
                            included_types=included_types,
                            excluded_types=excluded_types or None,
                            resume=resume,
                            tile_id=f"sub_{idx}",
                            max_results_per_request=self.max_results_per_request,
                            max_pages=self.max_pages_per_query,
                        )
                        if tile_res:
                            sub_responses.append(tile_res)

        if not sub_responses:
            return base_places, collection_time

        # Merge base + subdivided tiles and deduplicate by place ID
        merged_by_id: Dict[str, Dict[str, Any]] = {}
        ordered_places: List[Dict[str, Any]] = []
        for resp in [res_data, *sub_responses]:
            for p in resp.get("places", []):
                pid = p.get("id", "")
                if pid:
                    if pid not in merged_by_id:
                        merged_by_id[pid] = p
                        ordered_places.append(p)
                else:
                    ordered_places.append(p)

        return ordered_places, collection_time

    def collect_and_assign_businesses(
        self,
        gn_gdf: gpd.GeoDataFrame,
        category_queries: List[Any],
        selected_ds_ids: Optional[List[str]] = None,
        resume: bool = True,
        progress: Callable[..., None] | None = None,
    ) -> Tuple[pd.DataFrame, List[Dict[str, Any]]]:
        """
        Queries Google Places API per GN division for each category, filters/classifies records,
        and assigns each place to GN divisions via spatial join / boundary snapping.
        """
        if selected_ds_ids:
            target_gns = gn_gdf[gn_gdf["DS_Division_ID"].isin(selected_ds_ids)].copy()
        else:
            target_gns = gn_gdf.copy()

        self.logger.info(f"Target GN divisions for business collection: {len(target_gns)}")

        raw_businesses: List[Dict[str, Any]] = []
        filter_stats: Counter = Counter()

        for completed_gns, (_, gn_row) in enumerate(target_gns.iterrows()):
            gn_id = gn_row["GN_Division_ID"]
            ds_id = gn_row["DS_Division_ID"]
            rep_lat = gn_row["GN_PointOnSurface_Lat"]
            rep_lon = gn_row["GN_PointOnSurface_Lon"]
            geom = gn_row["geometry"]

            radius_m = self.compute_gn_bounding_radius(geom, rep_lon, rep_lat)

            for q in category_queries:
                cat_name, included_types, excluded_types = self._extract_query_spec(q)
                if progress is not None:
                    gn_name = gn_row.get("GN_Division_Name")
                    progress("businesses", gn_name=gn_name if isinstance(gn_name, str) else None,
                             category=cat_name, completed_gns=completed_gns, total_gns=len(target_gns))
                places, collection_time = self._fetch_places_for_gn_category(
                    gn_id=gn_id,
                    cat_name=cat_name,
                    geom=geom,
                    rep_lat=rep_lat,
                    rep_lon=rep_lon,
                    radius_m=radius_m,
                    included_types=included_types,
                    excluded_types=excluded_types,
                    resume=resume,
                )

                for p in places:
                    location = p.get("location", {})
                    plat = location.get("latitude")
                    plon = location.get("longitude")
                    if plat is None or plon is None:
                        continue

                    decision = self.classifier.evaluate_place(p, cat_name)
                    if not decision.accepted:
                        filter_stats[f"rejected:{cat_name}:{decision.reason}"] += 1
                        continue
                    filter_stats[f"accepted:{cat_name}:{decision.reason}"] += 1

                    display_name = p.get("displayName", {})
                    name_str = display_name.get("text", "") if isinstance(display_name, dict) else str(display_name)

                    raw_businesses.append({
                        "Business_ID": p.get("id", ""),
                        "Business_Name": name_str,
                        "Business_Category": cat_name,
                        "Is_Primary_Category": decision.is_primary,
                        "Google_Primary_Type": decision.primary_type,
                        "Google_Types": "|".join(decision.types),
                        "GPS_Latitude": float(plat),
                        "GPS_Longitude": float(plon),
                        "Query_GN_Division_ID": gn_id,
                        "Query_DS_Division_ID": ds_id,
                        "Google_Rating": p.get("rating"),
                        "Review_Count": p.get("userRatingCount"),
                        "Business_Status": p.get("businessStatus", "OPERATIONAL"),
                        "Data_Collection_At": collection_time,
                        "Data_Source": "Google Places API (New)"
                    })

        if progress is not None:
            progress("organising_businesses")

        if filter_stats:
            total_acc = sum(v for k, v in filter_stats.items() if k.startswith("accepted:"))
            total_rej = sum(v for k, v in filter_stats.items() if k.startswith("rejected:"))
            self.logger.info(
                f"Business classification summary: accepted={total_acc}, rejected={total_rej}."
            )
            rej_breakdown = {k.split(":", 1)[1]: v for k, v in filter_stats.items() if k.startswith("rejected:")}
            if rej_breakdown:
                self.logger.info(f"Rejection breakdown: {rej_breakdown}")

        # Deduplicate businesses by Business_ID + Business_Category
        biz_df = pd.DataFrame(raw_businesses)
        if biz_df.empty:
            self.logger.warning("No businesses collected.")
            empty_cols = [
                "Business_ID", "Business_Name", "Business_Category", "Is_Primary_Category",
                "Google_Primary_Type", "Google_Types", "GPS_Latitude", "GPS_Longitude",
                "GN_Division_ID", "DS_Division_ID", "Assignment_Method", "Google_Rating", "Review_Count",
                "Business_Status", "Data_Collection_At", "Data_Source"
            ]
            return pd.DataFrame(columns=empty_cols), []

        biz_df = biz_df.drop_duplicates(subset=["Business_ID", "Business_Category"]).copy()
        biz_df = self.classifier.resolve_primary_flags(biz_df)

        # Create GeoDataFrame for spatial join
        biz_geometry = [sg.Point(xy) for xy in zip(biz_df["GPS_Longitude"], biz_df["GPS_Latitude"])]
        biz_gdf = gpd.GeoDataFrame(biz_df, geometry=biz_geometry, crs="EPSG:4326")

        # Spatial Join — Point-in-Polygon
        joined_gdf = gpd.sjoin(
            biz_gdf,
            gn_gdf[["GN_Division_ID", "DS_Division_ID", "geometry"]],
            how="left",
            predicate="within"
        )

        assigned_records: List[Dict[str, Any]] = []

        # Build lookup for boundary snapping if point is outside all polygons
        gn_polygons = list(gn_gdf["geometry"])
        gn_ids = list(gn_gdf["GN_Division_ID"])
        ds_ids = list(gn_gdf["DS_Division_ID"])

        for _, row in joined_gdf.iterrows():
            assigned_gn = row.get("GN_Division_ID_right")
            assigned_ds = row.get("DS_Division_ID_right")
            assignment_method = "Direct"

            if pd.isna(assigned_gn) or not assigned_gn:
                # Snap to nearest GN division boundary
                pt = row["geometry"]
                min_dist = float("inf")
                nearest_idx = 0

                for i, poly in enumerate(gn_polygons):
                    dist = pt.distance(poly)
                    if dist < min_dist:
                        min_dist = dist
                        nearest_idx = i

                assigned_gn = gn_ids[nearest_idx]
                assigned_ds = ds_ids[nearest_idx]
                assignment_method = "Snapped"

            rec = {
                "Business_ID": row["Business_ID"],
                "Business_Name": row["Business_Name"],
                "Business_Category": row["Business_Category"],
                "Is_Primary_Category": bool(row["Is_Primary_Category"]),
                "Google_Primary_Type": row["Google_Primary_Type"],
                "Google_Types": row["Google_Types"],
                "GPS_Latitude": row["GPS_Latitude"],
                "GPS_Longitude": row["GPS_Longitude"],
                "GN_Division_ID": assigned_gn,
                "DS_Division_ID": assigned_ds,
                "Assignment_Method": assignment_method,
                "Google_Rating": row["Google_Rating"],
                "Review_Count": row["Review_Count"],
                "Business_Status": row["Business_Status"],
                "Data_Collection_At": row["Data_Collection_At"],
                "Data_Source": row["Data_Source"]
            }
            assigned_records.append(rec)

        final_assigned_df = pd.DataFrame(assigned_records)
        output_dir = Path("output")
        output_dir.mkdir(parents=True, exist_ok=True)
        csv_path = output_dir / "business_records_gn.csv"
        final_assigned_df.to_csv(csv_path, index=False)

        self.logger.info(f"Saved {len(final_assigned_df)} GN-assigned business records to: {csv_path}")
        return final_assigned_df, assigned_records
