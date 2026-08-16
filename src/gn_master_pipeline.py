from pathlib import Path
from datetime import datetime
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
        poi_distance_summary_df: pd.DataFrame
    ) -> pd.DataFrame:
        """
        Merges all GN-level datasets on GN_Division_ID and adds quality flags and run metadata.
        """
        # Base metadata from GN GeoDataFrame
        base_df = pd.DataFrame({
            "GN_Division_ID": gn_gdf["GN_Division_ID"],
            "GN_Division_Name": gn_gdf["GN_Division_Name"],
            "DS_Division_ID": gn_gdf["DS_Division_ID"],
            "DS_Division_Name": gn_gdf["DS_Division_Name"],
            "District_Name": gn_gdf["District_Name"],
            "GN_PointOnSurface_Lat": gn_gdf["GN_PointOnSurface_Lat"],
            "GN_PointOnSurface_Lon": gn_gdf["GN_PointOnSurface_Lon"]
        })

        # Merge Business Summary (Part C)
        merged = base_df.merge(
            business_summary_df,
            on=["GN_Division_ID", "DS_Division_ID"],
            how="left"
        )

        # Merge Accessibility Summary (Part D)
        access_cols = [c for c in accessibility_summary_df.columns if c not in ("OSM_Extraction_At", "OSM_Data_License", "Attribution_Text")]
        merged = merged.merge(
            accessibility_summary_df[access_cols],
            on=["GN_Division_ID", "DS_Division_ID"],
            how="left"
        )

        # Merge POI Distance Summary (Part F)
        merged = merged.merge(
            poi_distance_summary_df,
            on=["GN_Division_ID", "DS_Division_ID"],
            how="left"
        )

        # Compute Data_Quality_Flag
        def evaluate_quality(row):
            area = row.get("GN_Area_km2")
            tot_biz = row.get("Total_Business_Count")
            if pd.isna(area) or area <= 0:
                return "FLAGGED_INVALID_AREA"
            if pd.isna(tot_biz):
                return "FLAGGED_MISSING_BUSINESS_DATA"
            if tot_biz == 0:
                return "LIMITED_BUSINESS_COVERAGE"
            return "PASSED_VALIDATION"

        merged["Data_Quality_Flag"] = merged.apply(evaluate_quality, axis=1)
        merged["Pipeline_Run_ID"] = self.run_id
        merged["Data_Collection_At"] = datetime.now().isoformat()

        output_dir = Path("output")
        output_dir.mkdir(parents=True, exist_ok=True)
        csv_path = output_dir / "gn_division_master_dataset.csv"
        merged.to_csv(csv_path, index=False)

        self.logger.info(f"Saved final merged GN division master dataset ({len(merged)} rows) to: {csv_path}")
        return merged
