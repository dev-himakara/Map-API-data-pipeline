from pathlib import Path
from datetime import datetime
from typing import Dict, Any, List, Tuple
import pandas as pd
import geopandas as gpd
import shapely.geometry as sg
from shapely.ops import transform
import pyproj


def load_adm4_boundaries(config: Dict[str, Any], logger) -> gpd.GeoDataFrame:
    """
    Reads official ADM4/GN administrative boundaries file using GeoPandas.
    Validates P-code columns, normalizes P-code strings, standardizes schema,
    and logs dataset properties.
    """
    boundary_cfg = config.get("boundary", {})
    source_file_str = boundary_cfg.get("source_file", "input/admin_boundaries/lka_admbnda_adm4_gn.shp")
    source_path = Path(source_file_str)

    if not source_path.exists():
        raise FileNotFoundError(
            f"ADM4 boundary file not found at '{source_path}'. "
            f"Please download Sri Lanka COD-AB Admin Level 4 dataset from HDX and place shapefile in input/admin_boundaries/."
        )

    logger.info(f"Loading ADM4 boundary dataset from: {source_path}")
    gdf = gpd.read_file(source_path)

    if gdf.empty or "geometry" not in gdf.columns:
        raise ValueError(f"Boundary file at '{source_path}' contains no features or valid geometries.")

    # Helper for case-insensitive column lookup
    def get_actual_col(col_name: str) -> Optional[str]:
        if col_name in gdf.columns:
            return col_name
        col_lower = col_name.lower()
        for c in gdf.columns:
            if c.lower() == col_lower:
                return c
        return None

    # Validate mapped P-code columns
    field_map = boundary_cfg.get("field_mapping", {})
    pcode_target = field_map.get("gn_pcode", "ADM4_PCODE")
    pcode_col = get_actual_col(pcode_target)

    if not pcode_col:
        raise ValueError(
            f"Mapped GN P-code column '{pcode_target}' not found in boundary file. "
            f"Available columns: {list(gdf.columns)}"
        )

    # Standardize column mapping
    mapped_gdf = gpd.GeoDataFrame(gdf.copy(), geometry="geometry")
    
    mapped_gdf["gn_pcode"] = mapped_gdf[pcode_col].astype(str).str.strip().str.upper()
    mapped_gdf["gn_pcode_orig"] = mapped_gdf[pcode_col].astype(str)
    
    gn_name_col = get_actual_col(field_map.get("gn_name", "ADM4_EN")) or get_actual_col("adm4_name")
    ds_pcode_col = get_actual_col(field_map.get("ds_pcode", "ADM3_PCODE")) or get_actual_col("adm3_pcode")
    ds_name_col = get_actual_col(field_map.get("ds_name", "ADM3_EN")) or get_actual_col("adm3_name")
    dist_pcode_col = get_actual_col(field_map.get("district_pcode", "ADM2_PCODE")) or get_actual_col("adm2_pcode")
    dist_name_col = get_actual_col(field_map.get("district_name", "ADM2_EN")) or get_actual_col("adm2_name")

    mapped_gdf["gn_name"] = mapped_gdf[gn_name_col].astype(str) if gn_name_col and gn_name_col in mapped_gdf.columns else ""
    mapped_gdf["ds_pcode"] = mapped_gdf[ds_pcode_col].astype(str) if ds_pcode_col and ds_pcode_col in mapped_gdf.columns else ""
    mapped_gdf["ds_name"] = mapped_gdf[ds_name_col].astype(str) if ds_name_col and ds_name_col in mapped_gdf.columns else ""
    mapped_gdf["district_pcode"] = mapped_gdf[dist_pcode_col].astype(str) if dist_pcode_col and dist_pcode_col in mapped_gdf.columns else ""
    mapped_gdf["district_name"] = mapped_gdf[dist_name_col].astype(str) if dist_name_col and dist_name_col in mapped_gdf.columns else ""

    logger.info(
        f"Successfully loaded {len(mapped_gdf)} GN features. "
        f"CRS: {mapped_gdf.crs} | Geometry Type: {mapped_gdf.geometry.type.unique()}"
    )

    return mapped_gdf


def load_sampling_frame(path: Path) -> pd.DataFrame:
    """Reads and validates the location sampling frame CSV."""
    if not path.exists():
        raise FileNotFoundError(f"Sampling frame file not found: {path}")

    df = pd.read_csv(path)
    required_cols = {
        "Town_ID", "Tourism_Location_Label", "District", "DS_Division",
        "Boundary_Type", "Boundary_Source", "Search_Buffer_m", "Selected"
    }
    missing = required_cols - set(df.columns)
    if missing:
        raise ValueError(f"Sampling frame missing required columns: {missing}")

    if "GN_Names" not in df.columns and "GN_PCODEs" not in df.columns:
        raise ValueError("Sampling frame must contain at least 'GN_Names' or 'GN_PCODEs' column.")

    # Parse GN_Names and GN_PCODEs lists
    if "GN_Names" in df.columns:
        df["gn_name_list"] = df["GN_Names"].fillna("").astype(str).apply(
            lambda s: [n.strip() for n in s.split(";") if n.strip()]
        )
    else:
        df["gn_name_list"] = [[] for _ in range(len(df))]

    if "GN_PCODEs" in df.columns:
        df["gn_pcode_list"] = df["GN_PCODEs"].fillna("").astype(str).apply(
            lambda s: [p.strip().upper() for p in s.split(";") if p.strip()]
        )
    else:
        df["gn_pcode_list"] = [[] for _ in range(len(df))]

    return df


def validate_clusters_are_contiguous(
    town_id: str,
    component_polygons: List[sg.base.BaseGeometry],
    allow_noncontiguous: bool = False
) -> bool:
    """
    Checks if component GN polygons in a cluster intersect or touch each other.
    If separated components exist, raises ValueError unless allow_noncontiguous=True.
    """
    if len(component_polygons) <= 1:
        return True

    n = len(component_polygons)
    adj = {i: set() for i in range(n)}
    for i in range(n):
        for j in range(i + 1, n):
            if component_polygons[i].intersects(component_polygons[j]) or component_polygons[i].touches(component_polygons[j]):
                adj[i].add(j)
                adj[j].add(i)

    visited = set()
    queue = [0]
    visited.add(0)
    while queue:
        curr = queue.pop(0)
        for neighbor in adj[curr]:
            if neighbor not in visited:
                visited.add(neighbor)
                queue.append(neighbor)

    is_contiguous = (len(visited) == n)
    if not is_contiguous and not allow_noncontiguous:
        raise ValueError(
            f"Location '{town_id}' declared as a cluster of {n} GN divisions, "
            f"but component polygons are NOT contiguous (separated components detected)."
        )

    return is_contiguous


def build_location_boundaries(
    adm4_gdf: gpd.GeoDataFrame,
    sampling_frame: pd.DataFrame,
    config: Dict[str, Any],
    logger
) -> Tuple[gpd.GeoDataFrame, pd.DataFrame]:
    """
    Resolves GN_Names or GN_PCODEs for each selected location, filters ADM4 polygons,
    dissolves component polygons into location geometries, validates contiguity, and
    exports GeoJSON, metadata CSV, and GN name-to-pcode reference CSV.
    """
    boundary_cfg = config.get("boundary", {})
    working_crs = boundary_cfg.get("working_crs", "EPSG:5234")
    allow_noncontiguous = boundary_cfg.get("allow_noncontiguous_cluster", False)
    dataset_file = boundary_cfg.get("source_file", "")
    dataset_version = boundary_cfg.get("dataset_version", "1.0")

    selected_frame = sampling_frame[sampling_frame["Selected"].astype(str).str.strip().str.capitalize() == "Yes"].copy()
    if selected_frame.empty:
        raise ValueError("No locations selected (Selected == 'Yes') in sampling frame.")

    # Build lookup mappings for automatic GN_Names resolution
    all_dataset_pcodes = set(adm4_gdf["gn_pcode"])
    resolved_name_records = []

    # Process each location to get resolved P-codes list
    location_resolved_pcodes: Dict[str, List[str]] = {}

    for idx, row in selected_frame.iterrows():
        t_id = row["Town_ID"]
        district = str(row["District"]).strip()
        ds_div = str(row["DS_Division"]).strip()
        
        pcodes_input = row.get("gn_pcode_list", [])
        names_input = row.get("gn_name_list", [])

        final_pcodes = []

        if pcodes_input:
            final_pcodes = pcodes_input
        elif names_input:
            # Resolve GN names to P-codes automatically using ADM4 dataset
            for input_name in names_input:
                name_clean = input_name.strip().lower()
                
                # Match by gn_name
                matches = adm4_gdf[adm4_gdf["gn_name"].str.strip().str.lower() == name_clean]
                
                # Disambiguate by District and DS Division if multiple matches exist
                if len(matches) > 1 or (not matches.empty and district):
                    ds_matches = matches[
                        matches["ds_name"].str.strip().str.lower().str.contains(ds_div.lower(), regex=False) |
                        matches["district_name"].str.strip().str.lower().str.contains(district.lower(), regex=False)
                    ]
                    if not ds_matches.empty:
                        matches = ds_matches

                if matches.empty:
                    # Provide helpful error listing available GN names in that DS division
                    ds_gn_names = adm4_gdf[
                        adm4_gdf["ds_name"].str.strip().str.lower().str.contains(ds_div.lower(), regex=False)
                    ]["gn_name"].unique().tolist() if ds_div else []

                    raise ValueError(
                        f"Could not resolve GN Division name '{input_name}' for Location '{t_id}' "
                        f"(District: '{district}', DS Division: '{ds_div}').\n"
                        f"Available GN names in DS Division '{ds_div}': {ds_gn_names[:20]}"
                    )

                matched_row = matches.iloc[0]
                matched_pcode = matched_row["gn_pcode"]
                matched_name = matched_row["gn_name"]

                final_pcodes.append(matched_pcode)

                logger.info(f"Resolved GN Name '{input_name}' -> P-code '{matched_pcode}' ({matched_name}, DS: {matched_row['ds_name']}, District: {matched_row['district_name']})")
                
                resolved_name_records.append({
                    "Town_ID": t_id,
                    "Tourism_Location_Label": row["Tourism_Location_Label"],
                    "District": district,
                    "DS_Division": ds_div,
                    "Input_GN_Name": input_name,
                    "Resolved_GN_PCODE": matched_pcode,
                    "Resolved_GN_Name": matched_name,
                    "ADM3_DS_Name": matched_row["ds_name"],
                    "ADM2_District_Name": matched_row["district_name"]
                })
        else:
            raise ValueError(f"Location '{t_id}' in sampling frame has neither GN_PCODEs nor GN_Names specified.")

        location_resolved_pcodes[t_id] = final_pcodes
        selected_frame.at[idx, "gn_pcode_list"] = final_pcodes

    # Save resolved GN name reference table if names were used
    intermediates_dir = Path("output/intermediates")
    intermediates_dir.mkdir(parents=True, exist_ok=True)

    if resolved_name_records:
        resolved_ref_df = pd.DataFrame(resolved_name_records)
        resolved_ref_path = intermediates_dir / "gn_name_to_pcode_reference.csv"
        resolved_ref_df.to_csv(resolved_ref_path, index=False)
        logger.info(f"Exported GN name-to-pcode reference table to: {resolved_ref_path}")


    # Validate GN P-code presence and uniqueness
    all_selected_pcodes: Dict[str, str] = {}
    missing_pcodes = []
    duplicate_assignments = []

    for idx, row in selected_frame.iterrows():
        t_id = row["Town_ID"]
        pcodes = row["gn_pcode_list"]
        for pcode in pcodes:
            if pcode not in all_dataset_pcodes:
                missing_pcodes.append((t_id, pcode))
            if pcode in all_selected_pcodes:
                duplicate_assignments.append((pcode, all_selected_pcodes[pcode], t_id))
            all_selected_pcodes[pcode] = t_id

    if missing_pcodes:
        raise ValueError(f"Selected GN P-codes missing from ADM4 boundary dataset: {missing_pcodes}")

    if duplicate_assignments:
        raise ValueError(f"Duplicate GN P-code assignments across multiple Town_IDs: {duplicate_assignments}")

    # 2. Build dissolved geometries
    dissolved_records = []
    metadata_records = []
    proc_date = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    # Reproject ADM4 GDF to working metric CRS for area calculations
    adm4_metric = adm4_gdf.to_crs(working_crs)

    for idx, row in selected_frame.iterrows():
        t_id = row["Town_ID"]
        label = row["Tourism_Location_Label"]
        district = row["District"]
        ds_div = row["DS_Division"]
        pcodes = row["gn_pcode_list"]
        b_type = row["Boundary_Type"]
        b_source = row["Boundary_Source"]

        # Filter component features
        sub_gdf_metric = adm4_metric[adm4_metric["gn_pcode"].isin(pcodes)]
        sub_gdf_wgs84 = adm4_gdf[adm4_gdf["gn_pcode"].isin(pcodes)]

        # Check contiguity
        component_geoms = list(sub_gdf_wgs84.geometry)
        validate_clusters_are_contiguous(t_id, component_geoms, allow_noncontiguous=allow_noncontiguous)

        # Dissolve geometry in WGS84
        dissolved_geom_wgs84 = sub_gdf_wgs84.union_all() if hasattr(sub_gdf_wgs84, "union_all") else sub_gdf_wgs84.unary_union
        dissolved_geom_metric = sub_gdf_metric.union_all() if hasattr(sub_gdf_metric, "union_all") else sub_gdf_metric.unary_union
        area_m2 = float(dissolved_geom_metric.area)

        dissolved_rec = {
            "Town_ID": t_id,
            "Tourism_Location_Label": label,
            "District": district,
            "DS_Division": ds_div,
            "GN_PCODEs": ";".join(pcodes),
            "Boundary_Type": b_type,
            "Boundary_Source": b_source,
            "GN_Count": len(pcodes),
            "Boundary_Area_m2": round(area_m2, 2),
            "Boundary_Dataset_File": str(dataset_file),
            "Boundary_Dataset_Version": str(dataset_version),
            "Boundary_Processing_Date": proc_date,
            "geometry": dissolved_geom_wgs84
        }
        dissolved_records.append(dissolved_rec)

        meta_rec = {
            "Town_ID": t_id,
            "Tourism_Location_Label": label,
            "District": district,
            "DS_Division": ds_div,
            "GN_PCODEs": ";".join(pcodes),
            "GN_Count": len(pcodes),
            "Boundary_Area_m2": round(area_m2, 2),
            "Boundary_Type": b_type,
            "Boundary_Source": b_source,
            "Boundary_Dataset_File": str(dataset_file),
            "Boundary_Dataset_Version": str(dataset_version),
            "Boundary_Processing_Date": proc_date
        }
        metadata_records.append(meta_rec)

    location_boundaries_gdf = gpd.GeoDataFrame(dissolved_records, crs="EPSG:4326")
    metadata_df = pd.DataFrame(metadata_records)

    # Export derived GeoJSON and Metadata CSV
    output_dir = Path("output")
    output_dir.mkdir(parents=True, exist_ok=True)
    geojson_path = output_dir / "selected_tourism_location_boundaries.geojson"
    metadata_path = output_dir / "selected_tourism_location_boundary_metadata.csv"

    location_boundaries_gdf.to_file(geojson_path, driver="GeoJSON")
    metadata_df.to_csv(metadata_path, index=False)

    logger.info(f"Saved location boundaries to {geojson_path} and metadata to {metadata_path}")
    return location_boundaries_gdf, metadata_df


def generate_search_points_and_radii(
    location_boundaries: gpd.GeoDataFrame,
    sampling_frame: pd.DataFrame,
    config: Dict[str, Any],
    logger
) -> pd.DataFrame:
    """
    Projects dissolved boundary polygons to metric working_crs, calculates a representative
    interior point, transforms it back to WGS84 for Search_Latitude/Longitude, and computes
    the minimum bounding circular radius to cover the entire dissolved geometry + Search_Buffer_m.
    """
    boundary_cfg = config.get("boundary", {})
    working_crs = boundary_cfg.get("working_crs", "EPSG:5234")
    min_radius = float(boundary_cfg.get("minimum_api_radius_m", 1000))
    max_radius = float(boundary_cfg.get("maximum_api_radius_m", 50000))
    unusual_warn_radius = float(boundary_cfg.get("unusual_radius_warning_m", 10000))
    default_buffer = float(boundary_cfg.get("default_search_buffer_m", 500))

    # Join buffer setting from sampling frame
    buffer_map = dict(zip(sampling_frame["Town_ID"], sampling_frame["Search_Buffer_m"]))

    transformer_to_wgs84 = pyproj.Transformer.from_crs(working_crs, "EPSG:4326", always_xy=True)

    search_params = []

    for idx, row in location_boundaries.iterrows():
        t_id = row["Town_ID"]
        label = row["Tourism_Location_Label"]
        district = row["District"]
        geom_wgs84 = row["geometry"]

        buffer_m = float(buffer_map.get(t_id, default_buffer))

        # Project geometry to working CRS
        geom_metric = gpd.GeoSeries([geom_wgs84], crs="EPSG:4326").to_crs(working_crs).iloc[0]

        # Representative point guaranteed inside polygon
        rep_point_metric = geom_metric.representative_point()
        rx, ry = rep_point_metric.x, rep_point_metric.y

        # Transform representative point back to WGS84 (lon, lat)
        rlon, rlat = transformer_to_wgs84.transform(rx, ry)

        # Compute maximum distance from representative point to any boundary vertex
        if isinstance(geom_metric, sg.Polygon):
            boundary_coords = list(geom_metric.exterior.coords)
        elif isinstance(geom_metric, sg.MultiPolygon):
            boundary_coords = []
            for poly in geom_metric.geoms:
                boundary_coords.extend(list(poly.exterior.coords))
        else:
            boundary_coords = list(geom_metric.boundary.coords)

        max_dist_m = 0.0
        for cx, cy in boundary_coords:
            dist = rep_point_metric.distance(sg.Point(cx, cy))
            if dist > max_dist_m:
                max_dist_m = dist

        raw_radius_m = max_dist_m + buffer_m
        final_radius_m = min(max(raw_radius_m, min_radius), max_radius)

        if final_radius_m > unusual_warn_radius:
            logger.warning(
                f"Location '{t_id}' ({label}) generated an unusually large search radius: "
                f"{final_radius_m:.0f}m (Threshold: {unusual_warn_radius:.0f}m)"
            )

        rec = {
            "Town_ID": t_id,
            "Tourism_Location_Label": label,
            "District": district,
            "Search_Latitude": round(rlat, 6),
            "Search_Longitude": round(rlon, 6),
            "Computed_Coverage_Radius_m": round(max_dist_m, 2),
            "Search_Buffer_m": round(buffer_m, 2),
            "Final_API_Search_Radius_m": round(final_radius_m, 2),
            "Search_Point_Method": "representative_point"
        }
        search_params.append(rec)

    search_params_df = pd.DataFrame(search_params)
    
    # Save output CSV
    output_dir = Path("output")
    output_dir.mkdir(parents=True, exist_ok=True)
    csv_path = output_dir / "location_search_parameters.csv"
    search_params_df.to_csv(csv_path, index=False)
    
    logger.info(f"Exported location search parameters to: {csv_path}")
    return search_params_df
