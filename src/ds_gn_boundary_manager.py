from pathlib import Path
from datetime import datetime
from typing import Dict, Any, Tuple, Optional, List
import pandas as pd
import geopandas as gpd
import shapely.geometry as sg
from shapely.ops import nearest_points, transform
import pyproj


def load_ds_selection_frame(path: Path = Path("input/ds_division_selection.csv")) -> pd.DataFrame:
    """
    Reads and validates the target DS Division selection CSV file.
    Returns DataFrame of selected DS divisions where Selected == 'Yes'.
    """
    if not path.exists():
        return pd.DataFrame(columns=["District_Name", "DS_Division_ID", "DS_Division_Name", "Selected", "Notes"])

    df = pd.read_csv(path)
    if "Selected" in df.columns:
        selected_df = df[df["Selected"].astype(str).str.strip().str.capitalize() == "Yes"].copy()
    else:
        selected_df = df.copy()

    if "DS_Division_ID" in selected_df.columns:
        selected_df["DS_Division_ID"] = selected_df["DS_Division_ID"].astype(str).str.strip().str.upper()

    return selected_df


def load_and_prepare_ds_gn_boundaries(
    config: Dict[str, Any],
    logger,
    gn_file_path: Optional[str] = None,
    ds_file_path: Optional[str] = None
) -> Tuple[gpd.GeoDataFrame, gpd.GeoDataFrame, List[Dict[str, Any]]]:
    """
    Part A: Loads official DS division and GN division boundary polygons,
    validates topology, computes POINT-ON-SURFACE (representative_point) for every
    GN and DS division polygon, and attaches administrative metadata.

    Returns:
        (gn_gdf, ds_gdf, validation_logs)
    """
    boundary_cfg = config.get("boundary", {})
    working_crs = boundary_cfg.get("working_crs", "EPSG:5234")
    
    gn_path_str = gn_file_path or boundary_cfg.get("gn_source_file", boundary_cfg.get("source_file", "input/admin_boundaries/lka_admin4.geojson"))
    ds_path_str = ds_file_path or boundary_cfg.get("ds_source_file", "input/admin_boundaries/lka_admin3.geojson")

    gn_path = Path(gn_path_str)
    ds_path = Path(ds_path_str)

    if not gn_path.exists():
        raise FileNotFoundError(f"GN boundary file not found at '{gn_path}'.")

    logger.info(f"Loading GN boundary dataset from: {gn_path}")
    raw_gn_gdf = gpd.read_file(gn_path)

    if raw_gn_gdf.crs is None or raw_gn_gdf.crs.to_epsg() != 4326:
        raw_gn_gdf = raw_gn_gdf.to_crs("EPSG:4326")

    # Helper for case-insensitive column lookup
    def get_col(df: gpd.GeoDataFrame, possible_names: List[str]) -> Optional[str]:
        cols_lower = {c.lower(): c for c in df.columns}
        for name in possible_names:
            if name.lower() in cols_lower:
                return cols_lower[name.lower()]
        return None

    gn_pcode_col = get_col(raw_gn_gdf, ["gn_pcode", "adm4_pcode", "pcode"])
    gn_name_col = get_col(raw_gn_gdf, ["gn_name", "adm4_name", "name"])
    ds_pcode_col = get_col(raw_gn_gdf, ["ds_pcode", "adm3_pcode"])
    ds_name_col = get_col(raw_gn_gdf, ["ds_name", "adm3_name"])
    dist_name_col = get_col(raw_gn_gdf, ["district_name", "adm2_name"])

    if not gn_pcode_col or not ds_pcode_col:
        raise ValueError(f"GN file '{gn_path}' must contain GN P-code and DS P-code columns. Available: {list(raw_gn_gdf.columns)}")

    # Standardize GN GeoDataFrame
    gn_gdf = gpd.GeoDataFrame(raw_gn_gdf.copy(), geometry="geometry", crs="EPSG:4326")
    gn_gdf["GN_Division_ID"] = gn_gdf[gn_pcode_col].astype(str).str.strip().str.upper()
    gn_gdf["GN_Division_Name"] = gn_gdf[gn_name_col].astype(str).str.strip() if gn_name_col else ""
    gn_gdf["DS_Division_ID"] = gn_gdf[ds_pcode_col].astype(str).str.strip().str.upper()
    gn_gdf["DS_Division_Name"] = gn_gdf[ds_name_col].astype(str).str.strip() if ds_name_col else ""
    gn_gdf["District_Name"] = gn_gdf[dist_name_col].astype(str).str.strip() if dist_name_col else ""

    # Load or derive DS boundaries
    validation_logs: List[Dict[str, Any]] = []

    if ds_path.exists():
        logger.info(f"Loading official DS boundary dataset from separate GeoJSON: {ds_path}")
        raw_ds_gdf = gpd.read_file(ds_path)
        if raw_ds_gdf.crs is None or raw_ds_gdf.crs.to_epsg() != 4326:
            raw_ds_gdf = raw_ds_gdf.to_crs("EPSG:4326")

        ds_id_col = get_col(raw_ds_gdf, ["ds_pcode", "adm3_pcode", "pcode"])
        ds_name_col_ds = get_col(raw_ds_gdf, ["ds_name", "adm3_name", "name"])
        ds_dist_col_ds = get_col(raw_ds_gdf, ["district_name", "adm2_name"])

        if not ds_id_col:
            raise ValueError(f"DS boundary file '{ds_path}' missing DS P-code column. Columns: {list(raw_ds_gdf.columns)}")

        ds_gdf = gpd.GeoDataFrame(raw_ds_gdf.copy(), geometry="geometry", crs="EPSG:4326")
        ds_gdf["DS_Division_ID"] = ds_gdf[ds_id_col].astype(str).str.strip().str.upper()
        ds_gdf["DS_Division_Name"] = ds_gdf[ds_name_col_ds].astype(str).str.strip() if ds_name_col_ds else ""
        ds_gdf["District_Name"] = ds_gdf[ds_dist_col_ds].astype(str).str.strip() if ds_dist_col_ds else ""
        boundary_source = f"Official separate DS ({ds_path.name}) & GN ({gn_path.name})"
    else:
        logger.info(f"Separate DS boundary file '{ds_path}' not found. Dissolving GN polygons by DS_Division_ID...")
        ds_dissolved = gn_gdf.dissolve(by="DS_Division_ID", aggfunc={
            "DS_Division_Name": "first",
            "District_Name": "first"
        }).reset_index()
        ds_gdf = gpd.GeoDataFrame(ds_dissolved, geometry="geometry", crs="EPSG:4326")
        boundary_source = f"GN polygons dissolved to DS ({gn_path.name})"

    version_date = datetime.now().strftime("%Y-%m-%d")

    # Topology validation
    # 1. Check for duplicate GN_Division_IDs
    dup_gns = gn_gdf[gn_gdf.duplicated(subset=["GN_Division_ID"], keep=False)]
    if not dup_gns.empty:
        log_msg = f"Found {len(dup_gns)} duplicate GN_Division_ID records."
        logger.warning(log_msg)
        validation_logs.append({"check": "duplicate_gn_ids", "status": "FLAGGED", "detail": log_msg})

    # 2. Check for missing DS_Division_ID in GN
    missing_ds = gn_gdf[gn_gdf["DS_Division_ID"].isna() | (gn_gdf["DS_Division_ID"] == "")]
    if not missing_ds.empty:
        log_msg = f"Found {len(missing_ds)} GN records with missing DS_Division_ID."
        logger.warning(log_msg)
        validation_logs.append({"check": "missing_ds_parent", "status": "FLAGGED", "detail": log_msg})

    # 3. Compute Point-On-Surface for GN divisions
    gn_rep_points = gn_gdf.geometry.representative_point()
    gn_gdf["GN_PointOnSurface_Lon"] = gn_rep_points.x.round(6)
    gn_gdf["GN_PointOnSurface_Lat"] = gn_rep_points.y.round(6)

    # Validate that Point-On-Surface is inside GN polygon
    gn_pip_checks = gn_gdf.geometry.contains(gn_rep_points)
    if not gn_pip_checks.all():
        failed_count = len(gn_gdf[~gn_pip_checks])
        log_msg = f"{failed_count} GN representative points fell outside their polygon."
        logger.warning(log_msg)
        validation_logs.append({"check": "gn_point_on_surface_containment", "status": "FLAGGED", "detail": log_msg})
    else:
        validation_logs.append({"check": "gn_point_on_surface_containment", "status": "PASSED", "detail": "All GN point-on-surface points lie inside GN polygons."})

    # 4. Compute Point-On-Surface for DS divisions
    ds_rep_points = ds_gdf.geometry.representative_point()
    ds_gdf["DS_PointOnSurface_Lon"] = ds_rep_points.x.round(6)
    ds_gdf["DS_PointOnSurface_Lat"] = ds_rep_points.y.round(6)

    ds_pip_checks = ds_gdf.geometry.contains(ds_rep_points)
    if not ds_pip_checks.all():
        failed_count = len(ds_gdf[~ds_pip_checks])
        log_msg = f"{failed_count} DS representative points fell outside their polygon."
        logger.warning(log_msg)
        validation_logs.append({"check": "ds_point_on_surface_containment", "status": "FLAGGED", "detail": log_msg})
    else:
        validation_logs.append({"check": "ds_point_on_surface_containment", "status": "PASSED", "detail": "All DS point-on-surface points lie inside DS polygons."})

    # Add metadata fields
    gn_gdf["Boundary_Source"] = boundary_source
    gn_gdf["Boundary_Version_Date"] = version_date

    ds_gdf["Boundary_Source"] = boundary_source
    ds_gdf["Boundary_Version_Date"] = version_date

    # Validate parent containment (Every GN inside parent DS)
    # Join DS point-on-surface or lookup
    ds_lookup = ds_gdf.set_index("DS_Division_ID")
    for idx, row in gn_gdf.iterrows():
        ds_id = row["DS_Division_ID"]
        if ds_id in ds_lookup.index:
            ds_geom = ds_lookup.loc[ds_id, "geometry"]
            gn_geom = row["geometry"]
            # Soft check: intersection or containment
            if not ds_geom.intersects(gn_geom):
                log_msg = f"GN {row['GN_Division_ID']} does not intersect declared parent DS {ds_id}."
                logger.warning(log_msg)
                validation_logs.append({"check": "gn_parent_ds_topology", "status": "FLAGGED", "detail": log_msg})

    logger.info(f"Loaded and verified {len(gn_gdf)} GN divisions and {len(ds_gdf)} DS divisions.")
    return gn_gdf, ds_gdf, validation_logs


def compute_equal_area_km2(gdf: gpd.GeoDataFrame, projected_crs: str = "EPSG:5234") -> gpd.GeoDataFrame:
    """Computes area in square kilometers using equal-area projected CRS (EPSG:5234)."""
    gdf_metric = gdf.to_crs(projected_crs)
    gdf["Area_km2"] = (gdf_metric.geometry.area / 1e6).round(4)
    return gdf
