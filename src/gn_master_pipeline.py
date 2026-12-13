from pathlib import Path
from datetime import datetime, timezone
from typing import Dict, Any, List, Optional
import pandas as pd
import geopandas as gpd


class GNMasterPipeline:
    """
    Part G: Final Merged GN-Level Dataset.
    Merges Parts C (Business Summary), D (Accessibility Summary), and F (POI Distance Summary)
    with Part A GN boundary metadata to create 'gn_division_master_dataset.csv'.
    """

    def __init__(self, logger, run_id: Optional[str] = None):
        self.logger = logger
        self.run_id = run_id or f"RUN-{datetime.now().strftime('%Y%m%d-%H%M%S')}"

    def build_gn_master_dataset(
        self,
        gn_gdf: gpd.GeoDataFrame,
        business_summary_df: pd.DataFrame,
        accessibility_summary_df: pd.DataFrame,
        poi_distance_summary_df: pd.DataFrame,
        ds_dest_map: Optional[Dict[str, str]] = None
    ) -> pd.DataFrame:
        """
        Merges all GN-level datasets on GN_Division_ID and adds quality flags and run metadata.
        Outputs dataframe strictly adhering to required schema.
        """
        # Base metadata from GN GeoDataFrame
        base_df = pd.DataFrame({
            "gn_id": gn_gdf["GN_Division_ID"],
            "gn_name": gn_gdf["GN_Division_Name"],
            "ds_id": gn_gdf["DS_Division_ID"],
            "gn_point_on_surface_lat": gn_gdf["GN_PointOnSurface_Lat"],
            "gn_point_on_surface_lon": gn_gdf["GN_PointOnSurface_Lon"]
        })

        # Merge Business Summary (Part C)
        biz_cols = {"GN_Division_ID": "gn_id", "DS_Division_ID": "ds_id", "GN_Area_km2": "gn_area_km2"}
        categories = ["Accommodation", "Food_Beverage", "Wellness", "Retail_Handicrafts", "Activity_Tour"]
        for cat in categories:
            biz_cols[f"Business_Count_{cat}"] = f"business_count_{cat}"
            biz_cols[f"Business_Density_{cat}"] = f"business_density_{cat}"
            
        merged = base_df.merge(
            business_summary_df.rename(columns=biz_cols),
            on=["gn_id", "ds_id"],
            how="left"
        )

        # Merge Accessibility Summary (Part D)
        access_cols = {"GN_Division_ID": "gn_id", "DS_Division_ID": "ds_id", 
                       "Distance_to_Nearest_Bus_Station_m": "distance_to_bus_station_m",
                       "Distance_to_Nearest_Main_Road_m": "distance_to_main_road_m",
                       "Distance_to_Nearest_Railway_Station_m": "distance_to_railway_station_m",
                       "Distance_to_Nearest_Transport_Access_m": "distance_to_nearest_Transport_Access_m",
                       "Count_Transport_Access_within_2km": "count_Transport_Access_within_2km",
                       "Count_Transport_Access_within_5km": "count_Transport_Access_within_5km"}
        merged = merged.merge(
            accessibility_summary_df.rename(columns=access_cols),
            on=["gn_id", "ds_id"],
            how="left"
        )

        # Merge POI Distance Summary (Part F)
        poi_cols = {"GN_Division_ID": "gn_id", "DS_Division_ID": "ds_id"}
        poi_groups = ["Coastal_Asset", "Nature_Asset", "Cultural_Attraction", "Tourism_Activity"]
        for grp in poi_groups:
            poi_cols[f"Distance_to_Nearest_{grp}_m"] = f"distance_to_nearest_{grp}_m"
            poi_cols[f"Count_{grp}_within_2km"] = f"count_{grp}_within_2km"
            poi_cols[f"Count_{grp}_within_5km"] = f"count_{grp}_within_5km"

        merged = merged.merge(
            poi_distance_summary_df.rename(columns=poi_cols),
            on=["gn_id", "ds_id"],
            how="left"
        )

        # Compute Data_Quality_Flag
        def evaluate_quality(row):
            area = row.get("gn_area_km2")
            if pd.isna(area) or area <= 0:
                return "FLAGGED_INVALID_AREA"
            
            tot_biz = 0
            has_biz_data = False
            for cat in categories:
                col = f"business_count_{cat}"
                if col in row and not pd.isna(row[col]):
                    has_biz_data = True
                    tot_biz += row[col]
                    
            if not has_biz_data:
                return "FLAGGED_MISSING_BUSINESS_DATA"
            if tot_biz == 0:
                return "LIMITED_BUSINESS_COVERAGE"
            return "PASSED_VALIDATION"

        # Missing required schema columns: Add defaults
        merged["pipeline_run_id"] = self.run_id
        
        if ds_dest_map:
            merged["destination_type"] = merged["ds_id"].map(ds_dest_map).fillna("Unknown")
        else:
            merged["destination_type"] = "Unknown"
            
        merged["industrial_presence_flag"] = False
        merged["source_name"] = "Tourism SME Pipeline"
        merged["data_collection_date"] = pd.Timestamp.now(tz=timezone.utc)
        merged["data_quality_flag"] = merged.apply(evaluate_quality, axis=1)

        # Transport_Access metrics (prefer Part D computed values; fall back gracefully if absent)
        if "distance_to_nearest_Transport_Access_m" not in merged.columns:
            merged["distance_to_nearest_Transport_Access_m"] = merged[
                ["distance_to_bus_station_m", "distance_to_railway_station_m"]
            ].min(axis=1)
        if "count_Transport_Access_within_2km" not in merged.columns:
            merged["count_Transport_Access_within_2km"] = 0
        if "count_Transport_Access_within_5km" not in merged.columns:
            merged["count_Transport_Access_within_5km"] = 0

        # Enforce exact columns and dtypes
        schema_cols = [
            "pipeline_run_id", "ds_id", "gn_id", "gn_name", "destination_type",
            "gn_area_km2", "gn_point_on_surface_lat", "gn_point_on_surface_lon",
            "distance_to_bus_station_m", "distance_to_main_road_m", "distance_to_railway_station_m",
            "industrial_presence_flag",
            "source_name", "data_collection_date", "data_quality_flag"
        ]

        for cat in categories:
            schema_cols.extend([f"business_count_{cat}", f"business_density_{cat}"])
        
        for grp in poi_groups + ["Transport_Access"]:
            schema_cols.extend([f"distance_to_nearest_{grp}_m", f"count_{grp}_within_2km", f"count_{grp}_within_5km"])
        
        for col in schema_cols:
            if col not in merged.columns:
                merged[col] = None

        merged = merged[schema_cols]
        
        # Enforce dtypes
        merged["industrial_presence_flag"] = merged["industrial_presence_flag"].astype(bool)
        for cat in categories:
            merged[f"business_count_{cat}"] = merged[f"business_count_{cat}"].astype("Int64")
            merged[f"business_density_{cat}"] = merged[f"business_density_{cat}"].astype("float64")
        
        for grp in poi_groups + ["Transport_Access"]:
            merged[f"distance_to_nearest_{grp}_m"] = merged[f"distance_to_nearest_{grp}_m"].astype("float64")
            merged[f"count_{grp}_within_2km"] = merged[f"count_{grp}_within_2km"].astype("Int64")
            merged[f"count_{grp}_within_5km"] = merged[f"count_{grp}_within_5km"].astype("Int64")

        merged["gn_area_km2"] = merged["gn_area_km2"].astype("float64")
        merged["gn_point_on_surface_lat"] = merged["gn_point_on_surface_lat"].astype("float64")
        merged["gn_point_on_surface_lon"] = merged["gn_point_on_surface_lon"].astype("float64")
        merged["distance_to_bus_station_m"] = merged["distance_to_bus_station_m"].astype("float64")
        merged["distance_to_main_road_m"] = merged["distance_to_main_road_m"].astype("float64")
        merged["distance_to_railway_station_m"] = merged["distance_to_railway_station_m"].astype("float64")

        output_dir = Path("output")
        output_dir.mkdir(parents=True, exist_ok=True)
        csv_path = output_dir / "gn_division_master_dataset.csv"
        merged.to_csv(csv_path, index=False)

        self.logger.info(f"Saved final merged GN division master dataset ({len(merged)} rows) to: {csv_path}")
        return merged
