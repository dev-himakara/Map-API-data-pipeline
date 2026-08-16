from pathlib import Path
from typing import Dict, Any, List, Optional
import pandas as pd
import geopandas as gpd

from src.utils import haversine_distance


class GNPOIDistanceCalculator:
    """
    Part F: Distance from GN Divisions to Attractions/POIs.
    Measures geodesic distances from GN division Point-On-Surface to POI Point-On-Surface
    for each of the 4 attraction groups (Coastal_Asset, Nature_Asset, Cultural_Attraction, Tourism_Activity),
    computing nearest distance, count within 2km, and count within 5km.
    """

    GROUPS = ["Coastal_Asset", "Nature_Asset", "Cultural_Attraction", "Tourism_Activity"]

    def __init__(self, logger):
        self.logger = logger

    def compute_gn_poi_distances(
        self,
        gn_gdf: gpd.GeoDataFrame,
        ds_poi_master_df: pd.DataFrame
    ) -> pd.DataFrame:
        """
        Computes per-group distance and radius counts for each GN division.
        """
        distance_records: List[Dict[str, Any]] = []

        # Convert ds_poi_master to list of dicts for fast iteration
        pois = ds_poi_master_df.to_dict(orient="records") if not ds_poi_master_df.empty else []

        for idx, gn_row in gn_gdf.iterrows():
            gn_id = gn_row["GN_Division_ID"]
            ds_id = gn_row["DS_Division_ID"]
            gn_lat = gn_row["GN_PointOnSurface_Lat"]
            gn_lon = gn_row["GN_PointOnSurface_Lon"]

            rec: Dict[str, Any] = {
                "GN_Division_ID": gn_id,
                "DS_Division_ID": ds_id
            }

            # Group POIs by group
            pois_by_group: Dict[str, List[Dict[str, Any]]] = {g: [] for g in self.GROUPS}
            for poi in pois:
                p_group = poi.get("POI_Group")
                if p_group in pois_by_group:
                    pois_by_group[p_group].append(poi)

            for g in self.GROUPS:
                g_pois = pois_by_group[g]
                min_dist_m = float("inf")
                count_2km = 0
                count_5km = 0

                for poi in g_pois:
                    plat = poi["POI_PointOnSurface_Lat"]
                    plon = poi["POI_PointOnSurface_Lon"]
                    d = haversine_distance(gn_lat, gn_lon, plat, plon)

                    if d < min_dist_m:
                        min_dist_m = d

                    if d <= 2000.0:
                        count_2km += 1

                    if d <= 5000.0:
                        count_5km += 1

                nearest_dist_val = round(min_dist_m, 2) if min_dist_m != float("inf") else None
                rec[f"Distance_to_Nearest_{g}_m"] = nearest_dist_val
                rec[f"Count_{g}_within_2km"] = count_2km
                rec[f"Count_{g}_within_5km"] = count_5km

            distance_records.append(rec)

        summary_df = pd.DataFrame(distance_records)
        output_dir = Path("output")
        output_dir.mkdir(parents=True, exist_ok=True)
        csv_path = output_dir / "gn_poi_distance_summary.csv"
        summary_df.to_csv(csv_path, index=False)

        self.logger.info(f"Saved GN POI distance summary to: {csv_path}")
        return summary_df
