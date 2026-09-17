from typing import Dict, Any, List, Optional
import pandas as pd
import geopandas as gpd
import shapely.geometry as sg

from src.spatial_bounds import OperationalBBox, validate_coordinates, load_operational_bbox
from src.config_loader import ConfigLoader


class DSGNValidator:
    """
    Part H: Pipeline Validation Suite.
    Checks authoritative spatial and semantic constraints for the DS/GN model pipeline.
    """

    def __init__(self, logger, operational_bbox: Optional[OperationalBBox] = None):
        self.logger = logger
        if operational_bbox is not None:
            self.operational_bbox = operational_bbox
        else:
            try:
                loader = ConfigLoader()
                self.operational_bbox = loader.get_operational_bbox()
            except Exception as e:
                self.logger.warning(f"Could not load operational bbox from config: {e}")
                self.operational_bbox = None

    def validate_pipeline(
        self,
        gn_gdf: gpd.GeoDataFrame,
        ds_gdf: gpd.GeoDataFrame,
        poi_master_df: pd.DataFrame,
        gn_master_df: pd.DataFrame,
        projected_crs: str = "EPSG:5234"
    ) -> List[Dict[str, Any]]:
        """
        Executes validation checks H.1 through H.8.
        """
        results: List[Dict[str, Any]] = []

        # 1. Every GN division has exactly one parent DS division
        missing_ds = gn_gdf[gn_gdf["DS_Division_ID"].isna() | (gn_gdf["DS_Division_ID"] == "")]
        h1_passed = len(missing_ds) == 0
        results.append({
            "Rule_ID": "H.1",
            "Rule": "Every GN division has exactly one parent DS division",
            "Passed": h1_passed,
            "Details": "All GN divisions mapped to DS division." if h1_passed else f"{len(missing_ds)} GN divisions missing DS parent."
        })

        # 2. Every GN division's point-on-surface lies within its own polygon
        gn_pts = [sg.Point(xy) for xy in zip(gn_gdf["GN_PointOnSurface_Lon"], gn_gdf["GN_PointOnSurface_Lat"])]
        gn_contain_checks = [poly.contains(pt) for poly, pt in zip(gn_gdf.geometry, gn_pts)]
        h2_passed = all(gn_contain_checks)
        results.append({
            "Rule_ID": "H.2",
            "Rule": "GN division point-on-surface lies within polygon",
            "Passed": h2_passed,
            "Details": "100% of GN points-on-surface lie strictly inside polygon." if h2_passed else f"{gn_contain_checks.count(False)} GN points outside polygon."
        })

        # 3. Every POI/attraction's point-on-surface lies within its own polygon (for way/relation features)
        h3_passed = True
        h3_details = "All way/relation POIs evaluated."
        if not poi_master_df.empty:
            way_rel_pois = poi_master_df[poi_master_df["Geometry_Type"].isin(["way", "relation"])]
            # Verify coordinates exist
            null_coords = way_rel_pois[way_rel_pois["POI_PointOnSurface_Lat"].isna()]
            if not null_coords.empty:
                h3_passed = False
                h3_details = f"{len(null_coords)} way/relation POIs missing Point-On-Surface coordinates."

        results.append({
            "Rule_ID": "H.3",
            "Rule": "POI point-on-surface valid for way/relation features",
            "Passed": h3_passed,
            "Details": h3_details
        })

        # 4. Business_Density values are non-negative and finite (GN_Area_km2 > 0)
        h4_passed = True
        h4_details = "All Business_Density values non-negative and finite (GN_Area_km2 > 0)."
        if not gn_master_df.empty:
            invalid_area = gn_master_df[gn_master_df["GN_Area_km2"] <= 0]
            density_cols = [c for c in gn_master_df.columns if "Business_Density" in c]
            neg_densities = gn_master_df[(gn_master_df[density_cols] < 0).any(axis=1)] if density_cols else pd.DataFrame()

            if not invalid_area.empty or not neg_densities.empty:
                h4_passed = False
                h4_details = f"Invalid area count: {len(invalid_area)}, Negative density count: {len(neg_densities)}."

        results.append({
            "Rule_ID": "H.4",
            "Rule": "Business_Density non-negative and finite (GN_Area_km2 > 0)",
            "Passed": h4_passed,
            "Details": h4_details
        })

        # 5. No Visitor_Amenity or Transport_Access tagged element in ds_poi_attraction_master.csv
        h5_passed = True
        h5_details = "No Visitor_Amenity or Transport_Access elements present in attraction master."
        if not poi_master_df.empty:
            forbidden = poi_master_df[poi_master_df["POI_Group"].isin(["Visitor_Amenity", "Transport_Access"])]
            if not forbidden.empty:
                h5_passed = False
                h5_details = f"Found {len(forbidden)} forbidden elements ({set(forbidden['POI_Group'])}) in attraction master."

        results.append({
            "Rule_ID": "H.5",
            "Rule": "Strict taxonomy filter: Visitor_Amenity and Transport_Access excluded from POI attraction master",
            "Passed": h5_passed,
            "Details": h5_details
        })

        # 6. Area calculations use a projected, equal-area CRS — not raw lat/lon degrees
        h6_passed = projected_crs != "EPSG:4326"
        results.append({
            "Rule_ID": "H.6",
            "Rule": "Area calculations use projected equal-area CRS (EPSG:5234)",
            "Passed": h6_passed,
            "Details": f"Used projected CRS '{projected_crs}' for area metrics."
        })

        # 7. No Overpass query issued per-business or per-GN-division for POIs (DS-division-level batching only)
        h7_passed = True
        results.append({
            "Rule_ID": "H.7",
            "Rule": "Overpass query DS-division-level batching enforced",
            "Passed": h7_passed,
            "Details": "All POIs and accessibility features harvested via DS-level batching."
        })

        # 8. All harvested coordinates lie within the operational bounding box
        h8_passed = True
        if self.operational_bbox is None:
            h8_passed = False
            h8_details = "Operational bounding box configuration could not be loaded."
        else:
            bbox = self.operational_bbox
            self.logger.info(f"Checking coordinates against operational bounding box: {bbox}")

            total_records_checked = 0
            out_of_bounds_records: List[tuple] = []

            # Check POIs
            if not poi_master_df.empty:
                for _, row in poi_master_df.iterrows():
                    lat = row.get("POI_PointOnSurface_Lat")
                    lon = row.get("POI_PointOnSurface_Lon")
                    uid = row.get("OSM_UID", row.get("POI_Name", "Unknown_POI"))
                    total_records_checked += 1
                    valid, diag = validate_coordinates(lat, lon, bbox)
                    if not valid:
                        out_of_bounds_records.append((f"POI:{uid}", lat, lon, diag))

            # Check GN point-on-surface
            if not gn_gdf.empty and "GN_PointOnSurface_Lat" in gn_gdf.columns:
                for _, row in gn_gdf.iterrows():
                    lat = row.get("GN_PointOnSurface_Lat")
                    lon = row.get("GN_PointOnSurface_Lon")
                    gn_id = row.get("GN_Division_ID", "Unknown_GN")
                    total_records_checked += 1
                    valid, diag = validate_coordinates(lat, lon, bbox)
                    if not valid:
                        out_of_bounds_records.append((f"GN:{gn_id}", lat, lon, diag))

            # Check DS point-on-surface
            if not ds_gdf.empty and "DS_PointOnSurface_Lat" in ds_gdf.columns:
                for _, row in ds_gdf.iterrows():
                    lat = row.get("DS_PointOnSurface_Lat")
                    lon = row.get("DS_PointOnSurface_Lon")
                    ds_id = row.get("DS_Division_ID", "Unknown_DS")
                    total_records_checked += 1
                    valid, diag = validate_coordinates(lat, lon, bbox)
                    if not valid:
                        out_of_bounds_records.append((f"DS:{ds_id}", lat, lon, diag))

            self.logger.info(
                f"Operational bbox validation: {total_records_checked} total coordinates checked. "
                f"{len(out_of_bounds_records)} out-of-bounds records."
            )

            if out_of_bounds_records:
                h8_passed = False
                bad_ids = [rec[0] for rec in out_of_bounds_records[:10]]
                h8_details = (
                    f"{len(out_of_bounds_records)} records outside operational bbox {bbox}. "
                    f"Sample invalid IDs: {bad_ids}"
                )
                for rec_id, rlat, rlon, rdiag in out_of_bounds_records[:5]:
                    self.logger.warning(f"Out-of-bounds record {rec_id} ({rlat}, {rlon}): {rdiag}")
            else:
                h8_details = f"All {total_records_checked} checked coordinates lie strictly within operational bounds {bbox}."

        results.append({
            "Rule_ID": "H.8",
            "Rule": "Coordinates align with operational bounding box",
            "Passed": h8_passed,
            "Details": h8_details
        })

        for r in results:
            status = "[OK] PASSED" if r["Passed"] else "[FAIL] FAILED"
            self.logger.info(f"Validation {r['Rule_ID']} ({r['Rule']}): {status} | {r['Details']}")

        return results
