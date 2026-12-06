import math
from pathlib import Path
from datetime import datetime
from typing import Dict, Any, List, Optional, Tuple
import pandas as pd
import geopandas as gpd
import shapely.geometry as sg
from shapely.ops import nearest_points
import pyproj

from src.google_places_client import GooglePlacesClient
from src.cache_manager import CacheManager


class GNBusinessCollector:
    """
    Part B: Business Data Collection (Google Maps, GN-Scoped).
    Queries businesses per GN division and assigns businesses via Point-in-Polygon (PIP)
    spatial join, snapping geocoding outliers to nearest GN division boundary with 'Snapped' flag.
    """

    def __init__(
        self,
        places_client: Optional[GooglePlacesClient],
        cache_manager: CacheManager,
        logger,
        projected_crs: str = "EPSG:5234"
    ):
        self.places_client = places_client
        self.cache_manager = cache_manager
        self.logger = logger
        self.projected_crs = projected_crs

    def compute_gn_bounding_radius(self, gn_polygon: sg.base.BaseGeometry, rep_lon: float, rep_lat: float, buffer_m: float = 500.0) -> float:
        """
        Calculates search radius around representative point covering entire GN polygon + buffer.
        """
        rep_point = sg.Point(rep_lon, rep_lat)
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

    def collect_and_assign_businesses(
        self,
        gn_gdf: gpd.GeoDataFrame,
        category_queries: List[Any],
        selected_ds_ids: Optional[List[str]] = None,
        resume: bool = True
    ) -> Tuple[pd.DataFrame, List[Dict[str, Any]]]:
        """
        Queries Google Places API per GN division for each category, normalizes place records,
        and assigns each place to GN divisions via spatial join / boundary snapping.
        """
        if selected_ds_ids:
            target_gns = gn_gdf[gn_gdf["DS_Division_ID"].isin(selected_ds_ids)].copy()
        else:
            target_gns = gn_gdf.copy()

        self.logger.info(f"Target GN divisions for business collection: {len(target_gns)}")

        raw_businesses: List[Dict[str, Any]] = []

        for idx, gn_row in target_gns.iterrows():
            gn_id = gn_row["GN_Division_ID"]
            ds_id = gn_row["DS_Division_ID"]
            rep_lat = gn_row["GN_PointOnSurface_Lat"]
            rep_lon = gn_row["GN_PointOnSurface_Lon"]
            geom = gn_row["geometry"]

            radius_m = self.compute_gn_bounding_radius(geom, rep_lon, rep_lat)

            for q in category_queries:
                cat_name = getattr(q, "SME_Category", q.get("SME_Category") if isinstance(q, dict) else str(q))
                inc_type = getattr(q, "Google_Included_Type", q.get("Google_Included_Type") if isinstance(q, dict) else "lodging")

                # Fetch API response or load from cache
                if resume and self.cache_manager.has_google_places_cache(gn_id, cat_name):
                    res_data = self.cache_manager.load_google_places_cache(gn_id, cat_name)
                elif self.places_client:
                    res_data = self.places_client.search_nearby(
                        town_id=gn_id,
                        category=cat_name,
                        lat=rep_lat,
                        lon=rep_lon,
                        radius_m=radius_m,
                        included_type=inc_type,
                        resume=resume
                    )
                else:
                    res_data = {"places": []}

                places = res_data.get("places", [])
                collection_time = res_data.get("extraction_at", datetime.now().isoformat())

                for p in places:
                    location = p.get("location", {})
                    plat = location.get("latitude")
                    plon = location.get("longitude")
                    if plat is None or plon is None:
                        continue

                    display_name = p.get("displayName", {})
                    name_str = display_name.get("text", "") if isinstance(display_name, dict) else str(display_name)

                    raw_businesses.append({
                        "Business_ID": p.get("id", ""),
                        "Business_Name": name_str,
                        "Business_Category": cat_name,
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

        # Deduplicate businesses by Business_ID + Business_Category
        biz_df = pd.DataFrame(raw_businesses)
        if biz_df.empty:
            self.logger.warning("No businesses collected.")
            empty_cols = [
                "Business_ID", "Business_Name", "Business_Category", "GPS_Latitude", "GPS_Longitude",
                "GN_Division_ID", "DS_Division_ID", "Assignment_Method", "Google_Rating", "Review_Count",
                "Business_Status", "Data_Collection_At", "Data_Source"
            ]
            return pd.DataFrame(columns=empty_cols), []

        biz_df = biz_df.drop_duplicates(subset=["Business_ID", "Business_Category"]).copy()

        # Create GeoDataFrame for spatial join
        biz_geometry = [sg.Point(xy) for xy in zip(biz_df["GPS_Longitude"], biz_df["GPS_Latitude"])]
        biz_gdf = gpd.GeoDataFrame(biz_df, geometry=biz_geometry, crs="EPSG:4326")

        # Spatial Join — Point-in-Polygon
        # Perform sjoin with gn_gdf
        joined_gdf = gpd.sjoin(
            biz_gdf,
            gn_gdf[["GN_Division_ID", "DS_Division_ID", "geometry"]],
            how="left",
            predicate="within"
        )

        assigned_records: List[Dict[str, Any]] = []

        # Build spatial index / lookup for boundary snapping if point is outside all polygons
        gn_polygons = list(gn_gdf["geometry"])
        gn_ids = list(gn_gdf["GN_Division_ID"])
        ds_ids = list(gn_gdf["DS_Division_ID"])

        for idx, row in joined_gdf.iterrows():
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
