import json
import math
from pathlib import Path
from datetime import datetime
from typing import Dict, Any, List, Tuple, Optional
import pandas as pd
import numpy as np
import pyproj
from sklearn.cluster import KMeans
import yaml

import shapely.geometry as sg
from shapely.ops import transform as shapely_transform
import geopandas as gpd

from src.utils import haversine_distance
from src.osm_harvest_client import OSMHarvestClient
from src.geojson_exporter import GeoJSONExporter


def load_osm_source(
    search_params_df: pd.DataFrame,
    harvest_client: OSMHarvestClient,
    locations: Optional[List[str]] = None,
    force_refresh: bool = False,
    dry_run: bool = False,
    source_mode: str = "overpass",
    logger = None
) -> Dict[str, Dict[str, Any]]:
    """
    Harvests or reads cached raw OSM query responses for target locations.
    Returns a dict mapping Location_ID -> raw response dict.
    """
    if locations:
        loc_set = set(loc.upper() for loc in locations)
        search_params_df = search_params_df[search_params_df["Town_ID"].astype(str).str.upper().isin(loc_set)].copy()

    location_responses = {}

    for idx, row in search_params_df.iterrows():
        t_id = row["Town_ID"]
        lat = float(row["Search_Latitude"])
        lon = float(row["Search_Longitude"])
        radius_m = float(row["Final_API_Search_Radius_m"])

        resp = harvest_client.harvest_location_osm(
            town_id=t_id,
            lat=lat,
            lon=lon,
            base_radius_m=radius_m,
            force_refresh=force_refresh,
            dry_run=dry_run,
            source_mode=source_mode
        )
        location_responses[t_id] = resp

    return location_responses


def tags_indicate_polygon(tags: Dict[str, str]) -> bool:
    """Helper to check if OSM tags represent an area/polygon feature."""
    poly_keys = {"leisure", "natural", "landuse", "boundary", "historic", "building", "amenity", "tourism", "shop"}
    for k in poly_keys:
        if k in tags and tags[k] not in ("coastline", "viewpoint", "bus_stop", "guide"):
            return True
    return False


def normalize_osm_geometries(element: Dict[str, Any]) -> Tuple[Optional[float], Optional[float], str, Optional[Dict[str, Any]]]:
    """
    Extracts representative point coordinates (lat, lon), method, and GeoJSON geometry
    from an Overpass OSM element (node, way, or relation).
    """
    elem_type = element.get("type", "node")
    lat = element.get("lat")
    lon = element.get("lon")
    tags = element.get("tags", {})
    geom_nodes = element.get("geometry", [])

    raw_geom = None

    # Parse node geometry list if present (from Overpass out body geom)
    if geom_nodes and isinstance(geom_nodes, list) and len(geom_nodes) >= 2:
        coords = [[pt["lon"], pt["lat"]] for pt in geom_nodes if isinstance(pt, dict) and "lon" in pt and "lat" in pt]
        if len(coords) >= 3:
            is_closed = (coords[0] == coords[-1])
            if is_closed or tags_indicate_polygon(tags):
                if not is_closed:
                    coords.append(coords[0])
                raw_geom = {"type": "Polygon", "coordinates": [coords]}
            else:
                raw_geom = {"type": "LineString", "coordinates": coords}
        elif len(coords) == 2:
            raw_geom = {"type": "LineString", "coordinates": coords}

        if lat is None or lon is None:
            lats = [c[1] for c in coords]
            lons = [c[0] for c in coords]
            lat = float(sum(lats) / len(lats))
            lon = float(sum(lons) / len(lons))
            return lat, lon, f"{elem_type}_geom_centroid", raw_geom

    if lat is not None and lon is not None:
        if raw_geom is None:
            raw_geom = {"type": "Point", "coordinates": [float(lon), float(lat)]}
        return float(lat), float(lon), "node_direct" if elem_type == "node" else f"{elem_type}_direct", raw_geom

    # Check for center object (returned by Overpass out center)
    center = element.get("center", {})
    c_lat = center.get("lat")
    c_lon = center.get("lon")

    if c_lat is not None and c_lon is not None:
        method = "way_center" if elem_type == "way" else "relation_center"
        if raw_geom is None:
            raw_geom = {"type": "Point", "coordinates": [float(c_lon), float(c_lat)]}
        return float(c_lat), float(c_lon), method, raw_geom

    # Fallback to bounds centroid if bounds present
    bounds = element.get("bounds", {})
    if bounds:
        minlat, minlon = bounds.get("minlat"), bounds.get("minlon")
        maxlat, maxlon = bounds.get("maxlat"), bounds.get("maxlon")
        if all(v is not None for v in [minlat, minlon, maxlat, maxlon]):
            avg_lat = (minlat + maxlat) / 2.0
            avg_lon = (minlon + maxlon) / 2.0
            if raw_geom is None:
                raw_geom = {"type": "Point", "coordinates": [float(avg_lon), float(avg_lat)]}
            return float(avg_lat), float(avg_lon), "bounds_centroid", raw_geom

    return None, None, "invalid_geometry", None


def classify_osm_pois(
    elements: List[Dict[str, Any]],
    taxonomy_cfg: Dict[str, Any],
    group_priority: List[str]
) -> List[Dict[str, Any]]:
    """
    Classifies raw OSM elements into analytical POI Groups and Subtypes according to
    explicit key/value rules and group priority rankings.
    """
    classified_records = []

    for elem in elements:
        tags = elem.get("tags", {})
        if not tags:
            continue

        lat, lon, geom_method, raw_geom = normalize_osm_geometries(elem)
        if lat is None or lon is None:
            continue

        matched_specs = []  # List of (group, subtype, rule_id)

        for group_name, subtypes in taxonomy_cfg.items():
            for st_name, st_spec in subtypes.items():
                matched = False
                rule_desc = ""

                # Explicit keys check
                keys = st_spec.get("keys", {})
                for k, vals in keys.items():
                    if k in tags and tags[k] in vals:
                        matched = True
                        rule_desc = f"{k}={tags[k]}"
                        break

                # Wildcard keys check
                if not matched:
                    wildcards = st_spec.get("wildcard_keys", [])
                    for wk in wildcards:
                        if wk in tags:
                            matched = True
                            rule_desc = f"{wk}=*"
                            break

                if matched:
                    matched_specs.append((group_name, st_name, rule_desc))

        if not matched_specs:
            continue

        # Sort matched specs by group_priority
        def get_priority(spec):
            grp = spec[0]
            return group_priority.index(grp) if grp in group_priority else 999

        matched_specs.sort(key=get_priority)

        primary_group, primary_subtype, match_rule = matched_specs[0]
        matched_groups = list(dict.fromkeys(s[0] for s in matched_specs))
        matched_subtypes = list(dict.fromkeys(s[1] for s in matched_specs))
        multi_flag = len(matched_groups) > 1

        poi_name = tags.get("name") or tags.get("name:en") or None
        elem_type = elem.get("type", "node")

        # Skip unnamed child nodes of coastline ways (coastline is a line geometry, not hundreds of discrete point POIs)
        if primary_subtype == "Coastline" and elem_type == "node" and not poi_name:
            continue

        elem_id = elem.get("id")
        osm_uid = f"{elem_type}/{elem_id}"

        classified_records.append({
            "OSM_Element_Type": elem_type,
            "OSM_Element_ID": elem_id,
            "OSM_UID": osm_uid,
            "OSM_Version": elem.get("version"),
            "OSM_Timestamp": elem.get("timestamp"),
            "Latitude": lat,
            "Longitude": lon,
            "Geometry_Conversion_Method": geom_method,
            "Raw_Geometry_JSON": json.dumps(raw_geom) if raw_geom else None,
            "Raw_OSM_Tags_JSON": json.dumps(tags, ensure_ascii=False),
            "POI_Name": poi_name,
            "POI_Group": primary_group,
            "POI_Subtype": primary_subtype,
            "Matched_Groups_JSON": json.dumps(matched_groups),
            "Matched_Subtypes_JSON": json.dumps(matched_subtypes),
            "OSM_Match_Rule_ID": match_rule,
            "Multi_Type_Flag": multi_flag,
            "Is_Named": poi_name is not None and str(poi_name).strip() != ""
        })

    return classified_records


def build_temporary_poi_master(
    location_responses: Dict[str, Dict[str, Any]],
    search_params_df: pd.DataFrame,
    config_path: Path = Path("config/osm_poi_taxonomy.yaml"),
    focal_sme_df: Optional[pd.DataFrame] = None
) -> pd.DataFrame:
    """
    Consolidates classified POIs across locations, deduplicates by OSM_UID,
    assigns cross-location duplicates to the nearest location centroid,
    and produces output/osm_tourism_poi_master.csv.
    """
    with open(config_path, "r", encoding="utf-8") as f:
        config = yaml.safe_load(f)

    attr_cfg = config.get("attribution", {})
    taxonomy_cfg = config.get("taxonomy", {})
    group_priority = config.get("group_priority", [])

    loc_centroids = dict(zip(
        search_params_df["Town_ID"],
        zip(search_params_df["Search_Latitude"], search_params_df["Search_Longitude"])
    ))
    loc_names = dict(zip(search_params_df["Town_ID"], search_params_df["Tourism_Location_Label"]))

    # Extract focal business coordinates if present to exclude exact physical business matches
    focal_place_ids = set()
    if focal_sme_df is not None and "Google_Place_ID" in focal_sme_df.columns:
        focal_place_ids = set(focal_sme_df["Google_Place_ID"].dropna())

    all_poi_records = []

    for t_id, resp in location_responses.items():
        elements = resp.get("elements", [])
        q_hash = resp.get("query_hash", "N/A")
        ext_at = resp.get("extraction_at", datetime.now().isoformat())
        ext_source = resp.get("extraction_source", "overpass")

        classified = classify_osm_pois(elements, taxonomy_cfg, group_priority)

        for rec in classified:
            rec["Location_ID_Query"] = t_id
            rec["Location_Name_Query"] = loc_names.get(t_id, t_id)
            rec["OSM_Extraction_At"] = ext_at
            rec["OSM_Extraction_Source"] = ext_source
            rec["OSM_Query_Hash"] = q_hash
            rec["OSM_Data_License"] = attr_cfg.get("data_license", "ODbL 1.0")
            rec["Attribution_Text"] = attr_cfg.get("attribution_text", "© OpenStreetMap contributors")
            all_poi_records.append(rec)

    if not all_poi_records:
        # Return empty master DataFrame with correct schema
        return pd.DataFrame(columns=[
            "OSM_Element_Type", "OSM_Element_ID", "OSM_UID", "OSM_Version", "OSM_Timestamp",
            "OSM_Extraction_At", "OSM_Extraction_Source", "OSM_Query_Hash", "OSM_Data_License",
            "Attribution_Text", "Location_ID", "Location_Name", "Latitude", "Longitude",
            "Geometry_Conversion_Method", "Raw_OSM_Tags_JSON", "POI_Name", "POI_Group",
            "POI_Subtype", "Matched_Groups_JSON", "Matched_Subtypes_JSON", "OSM_Match_Rule_ID",
            "Multi_Type_Flag", "OSM_Data_Quality_Flag", "Is_Valid_Geometry", "Is_Named",
            "Is_Inside_Location_Boundary", "Is_Buffer_Only", "Duplicate_Candidate_Flag"
        ])

    df = pd.DataFrame(all_poi_records)

    loc_radii = dict(zip(
        search_params_df["Town_ID"],
        search_params_df["Final_API_Search_Radius_m"]
    ))

    # Load location boundary polygons for spatial containment check
    loc_boundaries_gdf = None
    b_path = Path("output/selected_tourism_location_boundaries.geojson")
    if b_path.exists():
        try:
            loc_boundaries_gdf = gpd.read_file(b_path)
        except Exception:
            loc_boundaries_gdf = None

    # Group by OSM_UID to assign nearest Location_ID and check boundary containment
    deduped_records = []
    grouped = df.groupby("OSM_UID")

    for osm_uid, group in grouped:
        first_row = group.iloc[0].to_dict()
        lat, lon = first_row["Latitude"], first_row["Longitude"]
        poi_pt = sg.Point(lon, lat)

        # Calculate distance to all location centroids
        nearest_loc_id = first_row["Location_ID_Query"]
        min_dist = float("inf")
        nearby_locs = []

        for loc_id, (c_lat, c_lon) in loc_centroids.items():
            d = haversine_distance(lat, lon, c_lat, c_lon)
            loc_r = float(loc_radii.get(loc_id, 5000.0))
            if d <= loc_r:
                nearby_locs.append(loc_id)
            if d < min_dist:
                min_dist = d
                nearest_loc_id = loc_id

        # Check containment in parent location boundary polygon
        is_inside = False
        is_buffer = False
        if loc_boundaries_gdf is not None and "Town_ID" in loc_boundaries_gdf.columns:
            match = loc_boundaries_gdf[loc_boundaries_gdf["Town_ID"].astype(str).str.upper() == str(nearest_loc_id).upper()]
            if not match.empty:
                poly = match.iloc[0].geometry
                if poly.contains(poi_pt):
                    is_inside = True
                else:
                    is_buffer = True

        target_r = float(loc_radii.get(nearest_loc_id, 5000.0))
        # If POI is beyond the search radius, mark buffer/containment flags accordingly
        if min_dist > target_r and not is_inside:
            is_inside = False
            is_buffer = False

        # Exclude POIs outside the location boundary and search radius buffer
        if not is_inside and not is_buffer:
            continue

        first_row["Location_ID"] = nearest_loc_id
        first_row["Location_Name"] = loc_names.get(nearest_loc_id, nearest_loc_id)
        first_row["Distance_To_Location_Centroid_m"] = min_dist
        first_row["Nearby_Location_IDs_JSON"] = json.dumps(nearby_locs)
        first_row["Is_Valid_Geometry"] = True
        first_row["Is_Inside_Location_Boundary"] = is_inside
        first_row["Is_Buffer_Only"] = is_buffer
        first_row["OSM_Data_Quality_Flag"] = "Valid"
        first_row["Duplicate_Candidate_Flag"] = False

        deduped_records.append(first_row)

    master_df = pd.DataFrame(deduped_records)

    # Soft duplicate candidate check (same primary subtype + dist < 10m + same name)
    for idx, row in master_df.iterrows():
        name = row["POI_Name"]
        if name and str(name).strip():
            same_sub = master_df[(master_df["POI_Subtype"] == row["POI_Subtype"]) & (master_df["OSM_UID"] != row["OSM_UID"])]
            for _, other in same_sub.iterrows():
                d = haversine_distance(row["Latitude"], row["Longitude"], other["Latitude"], other["Longitude"])
                if d < 10.0 and str(other.get("POI_Name", "")).lower() == str(name).lower():
                    master_df.at[idx, "Duplicate_Candidate_Flag"] = True
                    break

    output_dir = Path("output")
    output_dir.mkdir(parents=True, exist_ok=True)
    master_path = output_dir / "osm_tourism_poi_master.csv"
    master_df.to_csv(master_path, index=False)

    return master_df


def compute_business_osm_poi_features(
    focal_df: pd.DataFrame,
    poi_master_df: pd.DataFrame,
    tourism_tier_map: dict = None,
    logger = None
) -> pd.DataFrame:
    """
    Computes business-level OSM POI spatial features using a generalized group-level schema.
    All 6 POI groups produce consistent feature columns regardless of location type
    (Coastal, Hill Country, Heritage/Cultural, Urban, Emerging). Distance columns use
    99999.0 as a null-safe sentinel when no POI of a given group is present — this value
    is informative for ML (signals the group is absent at that location) and avoids
    structural nulls that break model training pipelines.
    """
    enriched_df = focal_df.copy()

    # Pre-parse POI coordinates and groups
    pois = poi_master_df.to_dict(orient="records") if not poi_master_df.empty else []

    # -------------------------------------------------------------------------
    # Initialize group-level feature accumulator lists
    # -------------------------------------------------------------------------
    # GROUP 1: Coastal_Asset — meaningful for coastal zones; large dist/zero count
    #          signals inland location to ML models (informative, not missing)
    coastal_dist_list, coastal_count_2k_list, coastal_count_5k_list = [], [], []

    # GROUP 2: Nature_Asset — forests, waterfalls, parks, peaks, tea estates, wetlands
    nature_dist_list, nature_count_2k_list, nature_count_5k_list, nature_div_2k_list = [], [], [], []

    # GROUP 3: Cultural_Attraction — temples, museums, ruins, forts, heritage sites
    cultural_dist_list, cultural_count_2k_list, cultural_count_5k_list, cultural_div_2k_list = [], [], [], []

    # GROUP 4: Tourism_Activity — surfing, hiking, safaris, tea tours, water sports
    activity_dist_list, activity_count_2k_list, activity_count_5k_list, activity_div_2k_list = [], [], [], []

    # GROUP 5: Transport_Access — bus stations, rail, taxi, ferry
    transport_dist_list, transport_count_2k_list = [], []

    # GROUP 6: Visitor_Amenity — restaurants, cafes, ATMs, hotels, pharmacies
    amenity_count_2k_list, amenity_count_5k_list, amenity_div_2k_list = [], [], []

    # Composite and location profile accumulator lists
    total_attraction_2k_list = []
    group_diversity_2k_list = []
    demand_score_list = []
    location_type_list = []
    coverage_flags = []

    # Null-safe sentinel for distances: 99999.0 m means "no POI of this group found"
    # This is a valid ML feature value — do not replace with NaN/None
    NULL_DIST = 99999.0

    for idx, b_row in enriched_df.iterrows():
        b_lat = float(b_row["Latitude"])
        b_lon = float(b_row["Longitude"])
        b_name = str(b_row.get("Business_Name", "")).strip().lower()
        b_loc = str(b_row.get("Assigned_Town_ID", b_row.get("Town_ID", "")))

        # Candidate POIs: same Location_ID or within 10km fallback
        location_pois = [
            p for p in pois
            if p.get("Location_ID") == b_loc
            or haversine_distance(b_lat, b_lon, float(p["Latitude"]), float(p["Longitude"])) <= 10000.0
        ]

        if not location_pois:
            # No OSM data available — all distances 99999.0, all counts 0
            coastal_dist_list.append(NULL_DIST); coastal_count_2k_list.append(0); coastal_count_5k_list.append(0)
            nature_dist_list.append(NULL_DIST); nature_count_2k_list.append(0); nature_count_5k_list.append(0); nature_div_2k_list.append(0)
            cultural_dist_list.append(NULL_DIST); cultural_count_2k_list.append(0); cultural_count_5k_list.append(0); cultural_div_2k_list.append(0)
            activity_dist_list.append(NULL_DIST); activity_count_2k_list.append(0); activity_count_5k_list.append(0); activity_div_2k_list.append(0)
            transport_dist_list.append(NULL_DIST); transport_count_2k_list.append(0)
            amenity_count_2k_list.append(0); amenity_count_5k_list.append(0); amenity_div_2k_list.append(0)
            total_attraction_2k_list.append(0); group_diversity_2k_list.append(0)
            demand_score_list.append(0.0)
            # Control tier override applies even with no OSM data
            if tourism_tier_map and tourism_tier_map.get(b_loc, "") == "Control":
                location_type_list.append("Non_Tourism_Control")
            else:
                location_type_list.append("Unknown")
            coverage_flags.append("No_OSM_POI_Data")
            continue

        # Compute geodesic distances; exclude exact self-match POIs
        valid_pois = []
        for p in location_pois:
            p_lat, p_lon = float(p["Latitude"]), float(p["Longitude"])
            d_m = haversine_distance(b_lat, b_lon, p_lat, p_lon)
            p_name = str(p.get("POI_Name", "")).strip().lower()
            if d_m < 20.0 and b_name and p_name and b_name == p_name:
                continue
            p_copy = dict(p)
            p_copy["dist_m"] = d_m
            valid_pois.append(p_copy)

        # ---- GROUP 1: Coastal_Asset ----
        coastal_pois = [p for p in valid_pois if p["POI_Group"] == "Coastal_Asset"]
        ca_min_dist = min((p["dist_m"] for p in coastal_pois), default=NULL_DIST)
        ca_2k = sum(1 for p in coastal_pois if p["dist_m"] <= 2000.0)
        ca_5k = sum(1 for p in coastal_pois if p["dist_m"] <= 5000.0)
        coastal_dist_list.append(round(ca_min_dist, 2))
        coastal_count_2k_list.append(ca_2k)
        coastal_count_5k_list.append(ca_5k)

        # ---- GROUP 2: Nature_Asset ----
        nature_pois = [p for p in valid_pois if p["POI_Group"] == "Nature_Asset"]
        na_min_dist = min((p["dist_m"] for p in nature_pois), default=NULL_DIST)
        na_2k = sum(1 for p in nature_pois if p["dist_m"] <= 2000.0)
        na_5k = sum(1 for p in nature_pois if p["dist_m"] <= 5000.0)
        na_div_2k = len(set(p["POI_Subtype"] for p in nature_pois if p["dist_m"] <= 2000.0))
        nature_dist_list.append(round(na_min_dist, 2))
        nature_count_2k_list.append(na_2k)
        nature_count_5k_list.append(na_5k)
        nature_div_2k_list.append(na_div_2k)

        # ---- GROUP 3: Cultural_Attraction ----
        cultural_pois = [p for p in valid_pois if p["POI_Group"] == "Cultural_Attraction"]
        cult_min_dist = min((p["dist_m"] for p in cultural_pois), default=NULL_DIST)
        cult_2k = sum(1 for p in cultural_pois if p["dist_m"] <= 2000.0)
        cult_5k = sum(1 for p in cultural_pois if p["dist_m"] <= 5000.0)
        cult_div_2k = len(set(p["POI_Subtype"] for p in cultural_pois if p["dist_m"] <= 2000.0))
        cultural_dist_list.append(round(cult_min_dist, 2))
        cultural_count_2k_list.append(cult_2k)
        cultural_count_5k_list.append(cult_5k)
        cultural_div_2k_list.append(cult_div_2k)

        # ---- GROUP 4: Tourism_Activity ----
        act_pois = [p for p in valid_pois if p["POI_Group"] == "Tourism_Activity"]
        act_min_dist = min((p["dist_m"] for p in act_pois), default=NULL_DIST)
        act_2k = sum(1 for p in act_pois if p["dist_m"] <= 2000.0)
        act_5k = sum(1 for p in act_pois if p["dist_m"] <= 5000.0)
        act_div_2k = len(set(p["POI_Subtype"] for p in act_pois if p["dist_m"] <= 2000.0))
        activity_dist_list.append(round(act_min_dist, 2))
        activity_count_2k_list.append(act_2k)
        activity_count_5k_list.append(act_5k)
        activity_div_2k_list.append(act_div_2k)

        # ---- GROUP 5: Transport_Access ----
        trans_pois = [p for p in valid_pois if p["POI_Group"] == "Transport_Access"]
        t_min_dist = min((p["dist_m"] for p in trans_pois), default=NULL_DIST)
        t_2k = sum(1 for p in trans_pois if p["dist_m"] <= 2000.0)
        transport_dist_list.append(round(t_min_dist, 2))
        transport_count_2k_list.append(t_2k)

        # ---- GROUP 6: Visitor_Amenity ----
        amen_pois = [p for p in valid_pois if p["POI_Group"] == "Visitor_Amenity"]
        am_2k = sum(1 for p in amen_pois if p["dist_m"] <= 2000.0)
        am_5k = sum(1 for p in amen_pois if p["dist_m"] <= 5000.0)
        am_div_2k = len(set(p["POI_Subtype"] for p in amen_pois if p["dist_m"] <= 2000.0))
        amenity_count_2k_list.append(am_2k)
        amenity_count_5k_list.append(am_5k)
        amenity_div_2k_list.append(am_div_2k)

        # ---- COMPOSITE FEATURES ----
        tot_attr_2k = ca_2k + na_2k + cult_2k + act_2k
        total_attraction_2k_list.append(tot_attr_2k)

        active_groups = sum([
            1 if ca_2k > 0 else 0,
            1 if na_2k > 0 else 0,
            1 if cult_2k > 0 else 0,
            1 if act_2k > 0 else 0,
        ])
        group_diversity_2k_list.append(active_groups)

        # ---- LOCATION_TYPE AUTO-DETECTION ----
        # POI-composition based classification. If Tourism_Tier is explicitly
        # declared as 'Control' in the sampling frame, that always overrides.
        if ca_2k >= 1 and ca_min_dist <= 1000.0:
            loc_type = "Coastal_Beach"
        elif cult_2k >= 3:
            loc_type = "Heritage_Cultural"
        elif na_2k >= 2 and na_min_dist <= 2000.0:
            loc_type = "Nature_Inland"
        elif am_2k >= 10:
            loc_type = "Urban_Mixed"
        elif tot_attr_2k >= 1:
            loc_type = "Emerging"
        else:
            loc_type = "Non_Tourism_Control"

        # Hard override: if sampling frame explicitly marks this as a Control location,
        # always classify as Non_Tourism_Control regardless of incidental POIs present.
        if tourism_tier_map and tourism_tier_map.get(b_loc, "") == "Control":
            loc_type = "Non_Tourism_Control"

        location_type_list.append(loc_type)

        # ---- TOURISM_DEMAND_SCORE (0.0 – 100.0) ----
        # Weighted composite of all tourism POI group counts within 2km.
        # Coastal and activity POIs are weighted highest as direct demand drivers.
        # Score = 0.0 for pure control locations; higher = richer tourism environment.
        # This can be used as: ML regression label, stratification variable, or feature.
        raw_score = (
            (ca_2k  * 10.0) +   # Coastal assets — strongest beach/coast demand signal
            (na_2k  *  5.0) +   # Nature assets — eco/hill zone signal
            (cult_2k * 5.0) +   # Cultural attractions — heritage zone signal
            (act_2k *  8.0) +   # Tourism activities — direct activity demand
            (t_2k   *  3.0) +   # Transport hubs — accessibility signal
            (am_2k  *  1.0)     # Visitor amenities — service infrastructure
        )
        demand_score = round(min(100.0, raw_score), 2)
        demand_score_list.append(demand_score)

        cov = "Good" if len(valid_pois) >= 10 else ("Limited" if len(valid_pois) > 0 else "No_OSM_POI_Data")
        coverage_flags.append(cov)

    # -------------------------------------------------------------------------
    # Assign group-level feature columns to enriched DataFrame
    # All 6 groups always present — no structural nulls regardless of location type
    # -------------------------------------------------------------------------

    # GROUP 1: Coastal_Asset
    enriched_df["Distance_To_Nearest_Coastal_Asset_m"] = coastal_dist_list
    enriched_df["Coastal_Asset_Count_Within_2km"] = coastal_count_2k_list
    enriched_df["Coastal_Asset_Count_Within_5km"] = coastal_count_5k_list

    # GROUP 2: Nature_Asset
    enriched_df["Distance_To_Nearest_Nature_Asset_m"] = nature_dist_list
    enriched_df["Nature_Asset_Count_Within_2km"] = nature_count_2k_list
    enriched_df["Nature_Asset_Count_Within_5km"] = nature_count_5k_list
    enriched_df["Nature_Asset_Diversity_Within_2km"] = nature_div_2k_list

    # GROUP 3: Cultural_Attraction
    enriched_df["Distance_To_Nearest_Cultural_Attraction_m"] = cultural_dist_list
    enriched_df["Cultural_Attraction_Count_Within_2km"] = cultural_count_2k_list
    enriched_df["Cultural_Attraction_Count_Within_5km"] = cultural_count_5k_list
    enriched_df["Cultural_Attraction_Diversity_Within_2km"] = cultural_div_2k_list

    # GROUP 4: Tourism_Activity
    enriched_df["Distance_To_Nearest_Tourism_Activity_m"] = activity_dist_list
    enriched_df["Tourism_Activity_Count_Within_2km"] = activity_count_2k_list
    enriched_df["Tourism_Activity_Count_Within_5km"] = activity_count_5k_list
    enriched_df["Tourism_Activity_Diversity_Within_2km"] = activity_div_2k_list

    # GROUP 5: Transport_Access
    enriched_df["Distance_To_Nearest_Transport_Hub_m"] = transport_dist_list
    enriched_df["Transport_Hub_Count_Within_2km"] = transport_count_2k_list

    # GROUP 6: Visitor_Amenity
    enriched_df["Visitor_Amenity_Count_Within_2km"] = amenity_count_2k_list
    enriched_df["Visitor_Amenity_Count_Within_5km"] = amenity_count_5k_list
    enriched_df["Visitor_Amenity_Diversity_Within_2km"] = amenity_div_2k_list

    # COMPOSITE
    enriched_df["Total_Tourism_POI_Count_Within_2km"] = total_attraction_2k_list
    enriched_df["OSM_POI_Group_Diversity_Within_2km"] = group_diversity_2k_list

    # TOURISM DEMAND SCORE (0.0–100.0 continuous ML feature / label proxy)
    enriched_df["Tourism_Demand_Score"] = demand_score_list

    # LOCATION TYPE (categorical ML feature)
    enriched_df["Location_Type"] = location_type_list
    enriched_df["OSM_POI_Coverage_Flag"] = coverage_flags

    return enriched_df


def build_osm_based_subzones(
    enriched_df: pd.DataFrame,
    working_crs: str = "EPSG:5234",
    tourism_tier_map: dict = None
) -> Tuple[pd.DataFrame, List[Dict[str, Any]]]:
    """
    Performs spatial metric coordinate projection (EPSG:5234) and KMeans clustering per Location_ID,
    calculates cluster profile metrics, and assigns transparent semantic labels.
    Control-tier locations (from tourism_tier_map) skip KMeans clustering entirely and receive
    Sub_Zone_Type = 'Non_Tourism_Control', keeping them isolated from the Tier 2 DSS lookup.
    """
    transformer = pyproj.Transformer.from_crs("EPSG:4326", working_crs, always_xy=True)

    # Load location boundary polygons for clipping if available
    loc_boundaries_gdf = None
    b_path = Path("output/selected_tourism_location_boundaries.geojson")
    if b_path.exists():
        try:
            loc_boundaries_gdf = gpd.read_file(b_path).to_crs(working_crs)
        except Exception:
            loc_boundaries_gdf = None

    transformer_to_wgs84 = pyproj.Transformer.from_crs(working_crs, "EPSG:4326", always_xy=True)

    enriched_with_sz = enriched_df.copy()
    subzone_records = []

    loc_column = "Assigned_Town_ID" if "Assigned_Town_ID" in enriched_df.columns else "Town_ID"

    for loc_id, loc_group in enriched_df.groupby(loc_column):
        n_businesses = len(loc_group)
        loc_name = loc_group["Tourism_Location_Label"].iloc[0] if "Tourism_Location_Label" in loc_group.columns else loc_id

        # ----------------------------------------------------------------
        # CONTROL LOCATIONS: skip clustering, assign Non_Tourism_Control
        # These are ML training control group locations with no tourism demand.
        # They should NOT appear in the Tier 2 DSS lookup table.
        # ----------------------------------------------------------------
        if tourism_tier_map and tourism_tier_map.get(str(loc_id), "") == "Control":
            sz_id = f"{loc_id}_CTRL"
            sz_type = "Non_Tourism_Control"
            sz_label = "Non-Tourism Control Area"
            indices = loc_group.index
            enriched_with_sz.loc[indices, "Sub_Zone_ID"] = sz_id
            enriched_with_sz.loc[indices, "Sub_Zone_Type"] = sz_type
            enriched_with_sz.loc[indices, "Sub_Zone_Label"] = sz_label
            enriched_with_sz.loc[indices, "Sub_Zone_Available"] = False
            # Note: intentionally NOT appended to subzone_records — excluded from DSS lookup
            continue

        # Retrieve parent location boundary polygon in metric CRS
        parent_loc_poly = None
        if loc_boundaries_gdf is not None and "Town_ID" in loc_boundaries_gdf.columns:
            match = loc_boundaries_gdf[loc_boundaries_gdf["Town_ID"].astype(str).str.upper() == str(loc_id).upper()]
            if not match.empty:
                parent_loc_poly = match.iloc[0].geometry

        if n_businesses >= 10:
            k = 2 if n_businesses <= 24 else 3

            # Project WGS84 coordinates to EPSG:5234 metric grid (lon, lat -> x, y)
            coords = []
            pts_metric = []
            for _, row in loc_group.iterrows():
                x, y = transformer.transform(float(row["Longitude"]), float(row["Latitude"]))
                coords.append([x, y])
                pts_metric.append(sg.Point(x, y))

            coords_arr = np.array(coords)

            # Fit KMeans clustering
            kmeans = KMeans(n_clusters=k, random_state=42, n_init=10)
            cluster_labels = kmeans.fit_predict(coords_arr)

            # Add cluster IDs to temporary copy
            loc_group_copy = loc_group.copy()
            loc_group_copy["Cluster_Label"] = cluster_labels

            # Process each sub-zone cluster
            cluster_profiles = []
            for cluster_idx in range(k):
                c_df = loc_group_copy[loc_group_copy["Cluster_Label"] == cluster_idx]
                sz_id = f"{loc_id}_SZ0{cluster_idx + 1}"

                # Calculate centroids in lat/lon
                c_lat = c_df["Latitude"].mean()
                c_lon = c_df["Longitude"].mean()

                # Calculate metric sub-zone boundary polygon
                c_pts = [sg.Point(transformer.transform(float(r["Longitude"]), float(r["Latitude"]))) for _, r in c_df.iterrows()]
                mp = sg.MultiPoint(c_pts)
                hull_metric = mp.convex_hull.buffer(150.0) if len(c_pts) >= 3 else mp.buffer(250.0)

                if parent_loc_poly is not None and not parent_loc_poly.is_empty:
                    try:
                        clipped_metric = hull_metric.intersection(parent_loc_poly)
                        if not clipped_metric.is_empty:
                            hull_metric = clipped_metric
                    except Exception:
                        pass

                # Transform polygon back to WGS84
                hull_wgs84 = shapely_transform(lambda x, y, z=None: transformer_to_wgs84.transform(x, y), hull_metric)

                # Use new generalized column names
                med_coastal_dist = c_df["Distance_To_Nearest_Coastal_Asset_m"].median() if "Distance_To_Nearest_Coastal_Asset_m" in c_df.columns else 99999.0
                med_trans_dist = c_df["Distance_To_Nearest_Transport_Hub_m"].median() if "Distance_To_Nearest_Transport_Hub_m" in c_df.columns else 99999.0
                mean_cultural_2k = c_df["Cultural_Attraction_Count_Within_2km"].mean() if "Cultural_Attraction_Count_Within_2km" in c_df.columns else 0.0
                mean_nature_2k = c_df["Nature_Asset_Count_Within_2km"].mean() if "Nature_Asset_Count_Within_2km" in c_df.columns else 0.0
                mean_act_2k = c_df["Tourism_Activity_Count_Within_2km"].mean() if "Tourism_Activity_Count_Within_2km" in c_df.columns else 0.0
                mean_tot_attr_2k = c_df["Total_Tourism_POI_Count_Within_2km"].mean() if "Total_Tourism_POI_Count_Within_2km" in c_df.columns else 0.0

                cluster_profiles.append({
                    "cluster_idx": cluster_idx,
                    "sz_id": sz_id,
                    "c_df": c_df,
                    "c_lat": c_lat,
                    "c_lon": c_lon,
                    "sz_poly_wgs84": hull_wgs84.__geo_interface__ if hasattr(hull_wgs84, "__geo_interface__") else None,
                    "med_coastal_dist": med_coastal_dist if not pd.isna(med_coastal_dist) else 99999.0,
                    "med_trans_dist": med_trans_dist if not pd.isna(med_trans_dist) else 99999.0,
                    "mean_cultural_2k": mean_cultural_2k,
                    "mean_nature_2k": mean_nature_2k,
                    "mean_act_2k": mean_act_2k,
                    "mean_tot_attr_2k": mean_tot_attr_2k,
                    "count": len(c_df)
                })

            # Rank sub-zones by total attraction density (descending)
            cluster_profiles.sort(key=lambda x: x["mean_tot_attr_2k"], reverse=True)

            # ----------------------------------------------------------------
            # Adaptive semantic labeling: 6 zone-aware sub-zone types
            # Priority order: Coastal > Transport > Heritage > Nature > Activity > Mixed
            # This ordering ensures coastal zones are always correctly identified
            # while inland/hill/heritage/urban locations get informative labels.
            # ----------------------------------------------------------------
            for profile in cluster_profiles:
                med_c = profile["med_coastal_dist"]
                med_t = profile["med_trans_dist"]
                mean_cult = profile["mean_cultural_2k"]
                mean_nat = profile["mean_nature_2k"]
                mean_act = profile["mean_act_2k"]

                if med_c <= 500.0:
                    # COASTAL ZONE: beach/lagoon within 500m
                    sz_type = "Coastal_Beach_Strip"
                    sz_label = "Coastal Beach Strip"
                elif med_t <= 500.0:
                    # URBAN / ANY ZONE: clustered around town transport hub
                    sz_type = "Town_Transport_Centre"
                    sz_label = "Town & Transport Centre"
                elif mean_cult >= 3.0:
                    # HERITAGE ZONE: Kandy, Sigiriya, Anuradhapura, Polonnaruwa
                    sz_type = "Heritage_Cultural_Core"
                    sz_label = "Heritage & Cultural Core"
                elif mean_nat >= 3.0:
                    # HILL / ECO ZONE: Ella, Nuwara Eliya, Sinharaja, Yala
                    sz_type = "Eco_Nature_Zone"
                    sz_label = "Eco & Nature Zone"
                elif mean_act >= 2.0:
                    # ACTIVITY ZONE: surfing, hiking, safari areas
                    sz_type = "Tourism_Activity_Hub"
                    sz_label = "Tourism Activity Hub"
                else:
                    # EMERGING / MIXED: limited OSM data or early-stage tourism
                    sz_type = "Inland_or_Mixed"
                    sz_label = "Inland / Mixed Area"

                profile["sz_type"] = sz_type
                profile["sz_label"] = sz_label

                # Assign Sub_Zone_ID and Sub_Zone_Type to businesses in enriched_with_sz
                indices = profile["c_df"].index
                enriched_with_sz.loc[indices, "Sub_Zone_ID"] = profile["sz_id"]
                enriched_with_sz.loc[indices, "Sub_Zone_Type"] = sz_type
                enriched_with_sz.loc[indices, "Sub_Zone_Label"] = sz_label
                enriched_with_sz.loc[indices, "Sub_Zone_Available"] = True

                subzone_records.append({
                    "Location_ID": loc_id,
                    "Location_Name": loc_name,
                    "Sub_Zone_ID": profile["sz_id"],
                    "Sub_Zone_Type": sz_type,
                    "Sub_Zone_Label": sz_label,
                    "Sub_Zone_Available": True,
                    "Business_Count": profile["count"],
                    "Sub_Zone_Centroid_Lat": profile["c_lat"],
                    "Sub_Zone_Centroid_Lon": profile["c_lon"],
                    "subzone_polygon_geometry": profile["sz_poly_wgs84"],
                    "c_df": profile["c_df"]
                })

        else:
            # Fallback for < 10 businesses: single location sub-zone
            sz_id = f"{loc_id}_SZ01"
            sz_type = "Whole_Location"
            sz_label = "Whole Location Area"

            indices = loc_group.index
            enriched_with_sz.loc[indices, "Sub_Zone_ID"] = sz_id
            enriched_with_sz.loc[indices, "Sub_Zone_Type"] = sz_type
            enriched_with_sz.loc[indices, "Sub_Zone_Label"] = sz_label
            enriched_with_sz.loc[indices, "Sub_Zone_Available"] = False

            parent_poly_wgs84_json = None
            if parent_loc_poly is not None and not parent_loc_poly.is_empty:
                wgs_poly = shapely_transform(lambda x, y, z=None: transformer_to_wgs84.transform(x, y), parent_loc_poly)
                parent_poly_wgs84_json = wgs_poly.__geo_interface__ if hasattr(wgs_poly, "__geo_interface__") else None

            subzone_records.append({
                "Location_ID": loc_id,
                "Location_Name": loc_name,
                "Sub_Zone_ID": sz_id,
                "Sub_Zone_Type": sz_type,
                "Sub_Zone_Label": sz_label,
                "Sub_Zone_Available": False,
                "Business_Count": n_businesses,
                "Sub_Zone_Centroid_Lat": loc_group["Latitude"].mean(),
                "Sub_Zone_Centroid_Lon": loc_group["Longitude"].mean(),
                "subzone_polygon_geometry": parent_poly_wgs84_json,
                "c_df": loc_group
            })

    return enriched_with_sz, subzone_records


def build_sub_zone_dss_lookup_osm(
    subzone_records: List[Dict[str, Any]],
    config_path: Path = Path("config/osm_poi_taxonomy.yaml")
) -> pd.DataFrame:
    """
    Builds the Tier 2 DSS lookup table (output/sub_zone_dss_lookup_osm.csv) broken down by
    (Location_ID, Sub_Zone_ID, SME_Category), aggregating concise median POI, competitor, and access features.
    """
    with open(config_path, "r", encoding="utf-8") as f:
        config = yaml.safe_load(f)

    attr_cfg = config.get("attribution", {})
    lookup_rows = []

    # Generalized group-level metric columns for the DSS lookup table
    poi_numeric_cols = [
        "Distance_To_Nearest_Coastal_Asset_m", "Coastal_Asset_Count_Within_2km",
        "Distance_To_Nearest_Nature_Asset_m", "Nature_Asset_Count_Within_2km",
        "Distance_To_Nearest_Cultural_Attraction_m", "Cultural_Attraction_Count_Within_2km",
        "Distance_To_Nearest_Tourism_Activity_m", "Tourism_Activity_Count_Within_2km",
        "Distance_To_Nearest_Transport_Hub_m", "Transport_Hub_Count_Within_2km",
        "Visitor_Amenity_Count_Within_2km",
        "Total_Tourism_POI_Count_Within_2km", "OSM_POI_Group_Diversity_Within_2km",
        "Same_Type_Competitor_Count_2km", "Distance_to_Bus_Station_m", "Distance_to_Main_Road_m"
    ]

    for sz_info in subzone_records:
        loc_id = sz_info["Location_ID"]
        loc_name = sz_info["Location_Name"]
        sz_id = sz_info["Sub_Zone_ID"]
        sz_type = sz_info["Sub_Zone_Type"]
        sz_label = sz_info["Sub_Zone_Label"]
        c_df = sz_info["c_df"]

        # Group by SME_Category within sub-zone
        for cat_name, cat_df in c_df.groupby("SME_Category"):
            row = {
                "Location_ID": loc_id,
                "Location_Name": loc_name,
                "Sub_Zone_ID": sz_id,
                "Sub_Zone_Type": sz_type,
                "Sub_Zone_Label": sz_label,
                "SME_Category": cat_name,
                "Business_Count": len(cat_df),
                "Sub_Zone_Centroid_Lat": round(cat_df["Latitude"].mean(), 6),
                "Sub_Zone_Centroid_Lon": round(cat_df["Longitude"].mean(), 6),
                # Adaptive DSS user-choice support flags
                # Each flag drives which DSS option card is shown for that sub-zone
                "Supports_Beach_Strip_Selection": (sz_type == "Coastal_Beach_Strip"),
                "Supports_Town_Transport_Selection": (sz_type == "Town_Transport_Centre"),
                "Supports_Heritage_Cultural_Selection": (sz_type == "Heritage_Cultural_Core"),
                "Supports_Eco_Nature_Selection": (sz_type == "Eco_Nature_Zone"),
                "Supports_Activity_Hub_Selection": (sz_type == "Tourism_Activity_Hub"),
                "Supports_Inland_Mixed_Selection": (sz_type == "Inland_or_Mixed"),
                "Attribution_Text": attr_cfg.get("attribution_text", "© OpenStreetMap contributors, available under the Open Database License (ODbL)"),
                "OSM_Data_License": attr_cfg.get("data_license", "ODbL 1.0")
            }

            # Aggregate median values for all generalized group-level POI features
            for col in poi_numeric_cols:
                target_col_name = "Competitor_Count_2km" if col == "Same_Type_Competitor_Count_2km" else col
                if col in cat_df.columns:
                    series = cat_df[col].dropna()
                    row[target_col_name] = round(series.median(), 2) if not series.empty else None
                elif target_col_name in cat_df.columns:
                    series = cat_df[target_col_name].dropna()
                    row[target_col_name] = round(series.median(), 2) if not series.empty else None
                else:
                    row[target_col_name] = None

            lookup_rows.append(row)

    df_lookup = pd.DataFrame(lookup_rows)

    # Sort deterministically
    if not df_lookup.empty:
        df_lookup.sort_values(by=["Location_ID", "Sub_Zone_ID", "SME_Category"], inplace=True)

    return df_lookup


def generate_osm_data_dictionary() -> pd.DataFrame:
    """Generates comprehensive data dictionary definitions for the business-level OSM POI dataset."""
    dict_records = [
        {"Column_Name": "Business_ID", "Data_Type": "String", "Feature_Group": "Identifiers", "Definition": "Unique focal business identifier (Google Place ID or assigned Case ID)", "Calculation": "Direct ID mapping", "Unit": "N/A", "Valid_Range": "Non-empty string", "Missing_Value_Policy": "Required", "Source": "Pipeline Core", "Available_At_Training": True, "Available_At_Tier1_Inference": False, "Available_At_Tier2_Inference": False, "Available_At_GPS_Inference": True, "Notes": "Primary Key"},
        {"Column_Name": "Business_Name", "Data_Type": "String", "Feature_Group": "Identifiers", "Definition": "Commercial name of focal SME business", "Calculation": "Cleaned business name", "Unit": "N/A", "Valid_Range": "Text", "Missing_Value_Policy": "Required", "Source": "Google Places API", "Available_At_Training": True, "Available_At_Tier1_Inference": False, "Available_At_Tier2_Inference": False, "Available_At_GPS_Inference": True, "Notes": "Descriptive field"},
        {"Column_Name": "Location_ID", "Data_Type": "String", "Feature_Group": "Identifiers", "Definition": "Predefined GN-cluster tourism location identifier", "Calculation": "GN-cluster spatial containment", "Unit": "N/A", "Valid_Range": "T001-T999", "Missing_Value_Policy": "Required", "Source": "Pipeline Core", "Available_At_Training": True, "Available_At_Tier1_Inference": True, "Available_At_Tier2_Inference": True, "Available_At_GPS_Inference": True, "Notes": "Spatial location key"},
        {"Column_Name": "Distance_To_Nearest_OSM_Beach_m", "Data_Type": "Float", "Feature_Group": "Coastal", "Definition": "Geodesic distance to nearest OSM natural=beach POI", "Calculation": "Vectorized Haversine distance", "Unit": "Meters", "Valid_Range": ">= 0.0", "Missing_Value_Policy": "Null if no beach found", "Source": "OpenStreetMap", "Available_At_Training": True, "Available_At_Tier1_Inference": False, "Available_At_Tier2_Inference": True, "Available_At_GPS_Inference": True, "Notes": "ODbL attributed"},
        {"Column_Name": "Beach_Count_Within_500m", "Data_Type": "Integer", "Feature_Group": "Coastal", "Definition": "Count of OSM beaches within 500 meters", "Calculation": "Count of natural=beach POIs <= 500m", "Unit": "Count", "Valid_Range": ">= 0", "Missing_Value_Policy": "0 if searched with no results", "Source": "OpenStreetMap", "Available_At_Training": True, "Available_At_Tier1_Inference": False, "Available_At_Tier2_Inference": True, "Available_At_GPS_Inference": True, "Notes": "ODbL attributed"},
        {"Column_Name": "Beach_Count_Within_2km", "Data_Type": "Integer", "Feature_Group": "Coastal", "Definition": "Count of OSM beaches within 2 kilometers", "Calculation": "Count of natural=beach POIs <= 2000m", "Unit": "Count", "Valid_Range": ">= 0", "Missing_Value_Policy": "0 if searched with no results", "Source": "OpenStreetMap", "Available_At_Training": True, "Available_At_Tier1_Inference": False, "Available_At_Tier2_Inference": True, "Available_At_GPS_Inference": True, "Notes": "ODbL attributed"},
        {"Column_Name": "Distance_To_Nearest_Nature_Asset_m", "Data_Type": "Float", "Feature_Group": "Nature", "Definition": "Geodesic distance to nearest OSM nature asset", "Calculation": "Vectorized Haversine distance", "Unit": "Meters", "Valid_Range": ">= 0.0", "Missing_Value_Policy": "Null if no nature asset found", "Source": "OpenStreetMap", "Available_At_Training": True, "Available_At_Tier1_Inference": False, "Available_At_Tier2_Inference": True, "Available_At_GPS_Inference": True, "Notes": "ODbL attributed"},
        {"Column_Name": "Nature_Asset_Count_Within_2km", "Data_Type": "Integer", "Feature_Group": "Nature", "Definition": "Count of OSM nature assets within 2km", "Calculation": "Count of Nature_Asset POIs <= 2000m", "Unit": "Count", "Valid_Range": ">= 0", "Missing_Value_Policy": "0 if searched with no results", "Source": "OpenStreetMap", "Available_At_Training": True, "Available_At_Tier1_Inference": False, "Available_At_Tier2_Inference": True, "Available_At_GPS_Inference": True, "Notes": "ODbL attributed"},
        {"Column_Name": "Distance_To_Nearest_Cultural_Attraction_m", "Data_Type": "Float", "Feature_Group": "Cultural", "Definition": "Geodesic distance to nearest OSM cultural attraction", "Calculation": "Vectorized Haversine distance", "Unit": "Meters", "Valid_Range": ">= 0.0", "Missing_Value_Policy": "Null if no cultural attraction found", "Source": "OpenStreetMap", "Available_At_Training": True, "Available_At_Tier1_Inference": False, "Available_At_Tier2_Inference": True, "Available_At_GPS_Inference": True, "Notes": "ODbL attributed"},
        {"Column_Name": "Cultural_Attraction_Count_Within_2km", "Data_Type": "Integer", "Feature_Group": "Cultural", "Definition": "Count of OSM cultural attractions within 2km", "Calculation": "Count of Cultural_Attraction POIs <= 2000m", "Unit": "Count", "Valid_Range": ">= 0", "Missing_Value_Policy": "0 if searched with no results", "Source": "OpenStreetMap", "Available_At_Training": True, "Available_At_Tier1_Inference": False, "Available_At_Tier2_Inference": True, "Available_At_GPS_Inference": True, "Notes": "ODbL attributed"},
        {"Column_Name": "Location_Type", "Data_Type": "String", "Feature_Group": "Location Profile", "Definition": "Auto-detected tourism zone type from harvested OSM POI composition", "Calculation": "Rule-based: Coastal_Beach if coastal POI within 1km, Heritage_Cultural if 3+ cultural within 2km, Nature_Inland if 2+ nature within 2km, Urban_Mixed if 10+ amenity, else Emerging", "Unit": "N/A", "Valid_Range": "Coastal_Beach, Heritage_Cultural, Nature_Inland, Urban_Mixed, Emerging", "Missing_Value_Policy": "Emerging if no OSM data", "Source": "Pipeline Derived (OSM)", "Available_At_Training": True, "Available_At_Tier1_Inference": True, "Available_At_Tier2_Inference": True, "Available_At_GPS_Inference": True, "Notes": "Categorical ML feature. No manual labelling required."},
        {"Column_Name": "Distance_To_Nearest_Coastal_Asset_m", "Data_Type": "Float", "Feature_Group": "Coastal_Asset", "Definition": "Geodesic distance to nearest OSM Coastal_Asset POI (beach, lagoon, coastline, mangrove, viewpoint)", "Calculation": "Vectorized Haversine. 99999.0 sentinel if no coastal asset found — informative inland signal for ML models", "Unit": "Meters", "Valid_Range": ">= 0.0, max sentinel 99999.0", "Missing_Value_Policy": "99999.0 (never null)", "Source": "OpenStreetMap", "Available_At_Training": True, "Available_At_Tier1_Inference": False, "Available_At_Tier2_Inference": True, "Available_At_GPS_Inference": True, "Notes": "ODbL. Large value = inland/hill/heritage location"},
        {"Column_Name": "Coastal_Asset_Count_Within_2km", "Data_Type": "Integer", "Feature_Group": "Coastal_Asset", "Definition": "Count of all Coastal_Asset POIs within 2km", "Calculation": "Count Coastal_Asset group POIs <= 2000m", "Unit": "Count", "Valid_Range": ">= 0", "Missing_Value_Policy": "0", "Source": "OpenStreetMap", "Available_At_Training": True, "Available_At_Tier1_Inference": False, "Available_At_Tier2_Inference": True, "Available_At_GPS_Inference": True, "Notes": "0 for inland = informative ML feature"},
        {"Column_Name": "Coastal_Asset_Count_Within_5km", "Data_Type": "Integer", "Feature_Group": "Coastal_Asset", "Definition": "Count of all Coastal_Asset POIs within 5km", "Calculation": "Count Coastal_Asset group POIs <= 5000m", "Unit": "Count", "Valid_Range": ">= 0", "Missing_Value_Policy": "0", "Source": "OpenStreetMap", "Available_At_Training": True, "Available_At_Tier1_Inference": False, "Available_At_Tier2_Inference": True, "Available_At_GPS_Inference": True, "Notes": "Catches nearby coast for semi-coastal towns"},
        {"Column_Name": "Distance_To_Nearest_Nature_Asset_m", "Data_Type": "Float", "Feature_Group": "Nature_Asset", "Definition": "Geodesic distance to nearest OSM Nature_Asset POI (park, waterfall, mountain peak, tea estate, forest, wetland, river, lake, wildlife sanctuary)", "Calculation": "Vectorized Haversine. 99999.0 sentinel if no nature asset found", "Unit": "Meters", "Valid_Range": ">= 0.0, max sentinel 99999.0", "Missing_Value_Policy": "99999.0 (never null)", "Source": "OpenStreetMap", "Available_At_Training": True, "Available_At_Tier1_Inference": False, "Available_At_Tier2_Inference": True, "Available_At_GPS_Inference": True, "Notes": "ODbL. Highly informative for Hill Country and Eco zones"},
        {"Column_Name": "Nature_Asset_Count_Within_2km", "Data_Type": "Integer", "Feature_Group": "Nature_Asset", "Definition": "Count of OSM Nature_Asset POIs within 2km", "Calculation": "Count Nature_Asset group POIs <= 2000m", "Unit": "Count", "Valid_Range": ">= 0", "Missing_Value_Policy": "0", "Source": "OpenStreetMap", "Available_At_Training": True, "Available_At_Tier1_Inference": False, "Available_At_Tier2_Inference": True, "Available_At_GPS_Inference": True, "Notes": "ODbL attributed"},
        {"Column_Name": "Nature_Asset_Count_Within_5km", "Data_Type": "Integer", "Feature_Group": "Nature_Asset", "Definition": "Count of OSM Nature_Asset POIs within 5km", "Calculation": "Count Nature_Asset group POIs <= 5000m", "Unit": "Count", "Valid_Range": ">= 0", "Missing_Value_Policy": "0", "Source": "OpenStreetMap", "Available_At_Training": True, "Available_At_Tier1_Inference": False, "Available_At_Tier2_Inference": True, "Available_At_GPS_Inference": True, "Notes": "ODbL attributed"},
        {"Column_Name": "Nature_Asset_Diversity_Within_2km", "Data_Type": "Integer", "Feature_Group": "Nature_Asset", "Definition": "Count of distinct Nature_Asset subtypes within 2km", "Calculation": "Distinct POI_Subtype set among Nature_Asset POIs <= 2000m", "Unit": "Count", "Valid_Range": ">= 0", "Missing_Value_Policy": "0", "Source": "OpenStreetMap", "Available_At_Training": True, "Available_At_Tier1_Inference": False, "Available_At_Tier2_Inference": True, "Available_At_GPS_Inference": True, "Notes": "High value = rich eco / hill zone"},
        {"Column_Name": "Distance_To_Nearest_Cultural_Attraction_m", "Data_Type": "Float", "Feature_Group": "Cultural_Attraction", "Definition": "Geodesic distance to nearest OSM Cultural_Attraction POI (Buddhist temples, Hindu kovils, mosques, churches, ruins, forts, monuments, museums, heritage sites)", "Calculation": "Vectorized Haversine. 99999.0 sentinel if no cultural attraction found", "Unit": "Meters", "Valid_Range": ">= 0.0, max sentinel 99999.0", "Missing_Value_Policy": "99999.0 (never null)", "Source": "OpenStreetMap", "Available_At_Training": True, "Available_At_Tier1_Inference": False, "Available_At_Tier2_Inference": True, "Available_At_GPS_Inference": True, "Notes": "ODbL. Highly informative for Heritage zone (Kandy, Sigiriya, Anuradhapura)"},
        {"Column_Name": "Cultural_Attraction_Count_Within_2km", "Data_Type": "Integer", "Feature_Group": "Cultural_Attraction", "Definition": "Count of OSM Cultural_Attraction POIs within 2km", "Calculation": "Count Cultural_Attraction group POIs <= 2000m", "Unit": "Count", "Valid_Range": ">= 0", "Missing_Value_Policy": "0", "Source": "OpenStreetMap", "Available_At_Training": True, "Available_At_Tier1_Inference": False, "Available_At_Tier2_Inference": True, "Available_At_GPS_Inference": True, "Notes": "ODbL attributed"},
        {"Column_Name": "Cultural_Attraction_Count_Within_5km", "Data_Type": "Integer", "Feature_Group": "Cultural_Attraction", "Definition": "Count of OSM Cultural_Attraction POIs within 5km", "Calculation": "Count Cultural_Attraction group POIs <= 5000m", "Unit": "Count", "Valid_Range": ">= 0", "Missing_Value_Policy": "0", "Source": "OpenStreetMap", "Available_At_Training": True, "Available_At_Tier1_Inference": False, "Available_At_Tier2_Inference": True, "Available_At_GPS_Inference": True, "Notes": "ODbL attributed"},
        {"Column_Name": "Cultural_Attraction_Diversity_Within_2km", "Data_Type": "Integer", "Feature_Group": "Cultural_Attraction", "Definition": "Count of distinct Cultural_Attraction subtypes within 2km", "Calculation": "Distinct POI_Subtype set among Cultural_Attraction POIs <= 2000m", "Unit": "Count", "Valid_Range": ">= 0", "Missing_Value_Policy": "0", "Source": "OpenStreetMap", "Available_At_Training": True, "Available_At_Tier1_Inference": False, "Available_At_Tier2_Inference": True, "Available_At_GPS_Inference": True, "Notes": "Multi-faith / multi-type heritage richness indicator"},
        {"Column_Name": "Distance_To_Nearest_Tourism_Activity_m", "Data_Type": "Float", "Feature_Group": "Tourism_Activity", "Definition": "Geodesic distance to nearest OSM Tourism_Activity POI (surfing, scuba, hiking, zip-line, elephant safari, tea factory tour, botanical garden, camp site)", "Calculation": "Vectorized Haversine. 99999.0 sentinel if no activity found", "Unit": "Meters", "Valid_Range": ">= 0.0, max sentinel 99999.0", "Missing_Value_Policy": "99999.0 (never null)", "Source": "OpenStreetMap", "Available_At_Training": True, "Available_At_Tier1_Inference": False, "Available_At_Tier2_Inference": True, "Available_At_GPS_Inference": True, "Notes": "ODbL attributed"},
        {"Column_Name": "Tourism_Activity_Count_Within_2km", "Data_Type": "Integer", "Feature_Group": "Tourism_Activity", "Definition": "Count of OSM Tourism_Activity POIs within 2km", "Calculation": "Count Tourism_Activity group POIs <= 2000m", "Unit": "Count", "Valid_Range": ">= 0", "Missing_Value_Policy": "0", "Source": "OpenStreetMap", "Available_At_Training": True, "Available_At_Tier1_Inference": False, "Available_At_Tier2_Inference": True, "Available_At_GPS_Inference": True, "Notes": "ODbL attributed"},
        {"Column_Name": "Tourism_Activity_Count_Within_5km", "Data_Type": "Integer", "Feature_Group": "Tourism_Activity", "Definition": "Count of OSM Tourism_Activity POIs within 5km", "Calculation": "Count Tourism_Activity group POIs <= 5000m", "Unit": "Count", "Valid_Range": ">= 0", "Missing_Value_Policy": "0", "Source": "OpenStreetMap", "Available_At_Training": True, "Available_At_Tier1_Inference": False, "Available_At_Tier2_Inference": True, "Available_At_GPS_Inference": True, "Notes": "ODbL attributed"},
        {"Column_Name": "Tourism_Activity_Diversity_Within_2km", "Data_Type": "Integer", "Feature_Group": "Tourism_Activity", "Definition": "Count of distinct Tourism_Activity subtypes within 2km", "Calculation": "Distinct POI_Subtype set among Tourism_Activity POIs <= 2000m", "Unit": "Count", "Valid_Range": ">= 0", "Missing_Value_Policy": "0", "Source": "OpenStreetMap", "Available_At_Training": True, "Available_At_Tier1_Inference": False, "Available_At_Tier2_Inference": True, "Available_At_GPS_Inference": True, "Notes": "High = diverse activity zone"},
        {"Column_Name": "Distance_To_Nearest_Transport_Hub_m", "Data_Type": "Float", "Feature_Group": "Transport_Access", "Definition": "Geodesic distance to nearest OSM Transport_Access hub (bus station, railway station, taxi stand, ferry terminal, aerodrome)", "Calculation": "Vectorized Haversine. 99999.0 sentinel if no hub found", "Unit": "Meters", "Valid_Range": ">= 0.0, max sentinel 99999.0", "Missing_Value_Policy": "99999.0 (never null)", "Source": "OpenStreetMap", "Available_At_Training": True, "Available_At_Tier1_Inference": False, "Available_At_Tier2_Inference": True, "Available_At_GPS_Inference": True, "Notes": "ODbL attributed"},
        {"Column_Name": "Transport_Hub_Count_Within_2km", "Data_Type": "Integer", "Feature_Group": "Transport_Access", "Definition": "Count of OSM Transport_Access hubs within 2km", "Calculation": "Count Transport_Access group POIs <= 2000m", "Unit": "Count", "Valid_Range": ">= 0", "Missing_Value_Policy": "0", "Source": "OpenStreetMap", "Available_At_Training": True, "Available_At_Tier1_Inference": False, "Available_At_Tier2_Inference": True, "Available_At_GPS_Inference": True, "Notes": "ODbL attributed"},
        {"Column_Name": "Visitor_Amenity_Count_Within_2km", "Data_Type": "Integer", "Feature_Group": "Visitor_Amenity", "Definition": "Count of OSM Visitor_Amenity POIs within 2km (restaurants, cafes, ATMs, banks, hotels, guest houses, pharmacies, supermarkets, parking)", "Calculation": "Count Visitor_Amenity group POIs <= 2000m", "Unit": "Count", "Valid_Range": ">= 0", "Missing_Value_Policy": "0", "Source": "OpenStreetMap", "Available_At_Training": True, "Available_At_Tier1_Inference": False, "Available_At_Tier2_Inference": True, "Available_At_GPS_Inference": True, "Notes": "Universal across all zone types"},
        {"Column_Name": "Visitor_Amenity_Count_Within_5km", "Data_Type": "Integer", "Feature_Group": "Visitor_Amenity", "Definition": "Count of OSM Visitor_Amenity POIs within 5km", "Calculation": "Count Visitor_Amenity group POIs <= 5000m", "Unit": "Count", "Valid_Range": ">= 0", "Missing_Value_Policy": "0", "Source": "OpenStreetMap", "Available_At_Training": True, "Available_At_Tier1_Inference": False, "Available_At_Tier2_Inference": True, "Available_At_GPS_Inference": True, "Notes": "ODbL attributed"},
        {"Column_Name": "Visitor_Amenity_Diversity_Within_2km", "Data_Type": "Integer", "Feature_Group": "Visitor_Amenity", "Definition": "Count of distinct Visitor_Amenity subtypes within 2km", "Calculation": "Distinct POI_Subtype set among Visitor_Amenity POIs <= 2000m", "Unit": "Count", "Valid_Range": ">= 0", "Missing_Value_Policy": "0", "Source": "OpenStreetMap", "Available_At_Training": True, "Available_At_Tier1_Inference": False, "Available_At_Tier2_Inference": True, "Available_At_GPS_Inference": True, "Notes": "High value = well-serviced tourism zone"},
        {"Column_Name": "Total_Tourism_POI_Count_Within_2km", "Data_Type": "Integer", "Feature_Group": "Composite", "Definition": "Sum of Coastal_Asset, Nature_Asset, Cultural_Attraction, and Tourism_Activity POI counts within 2km", "Calculation": "Coastal_2km + Nature_2km + Cultural_2km + Activity_2km", "Unit": "Count", "Valid_Range": ">= 0", "Missing_Value_Policy": "0", "Source": "OpenStreetMap", "Available_At_Training": True, "Available_At_Tier1_Inference": False, "Available_At_Tier2_Inference": True, "Available_At_GPS_Inference": True, "Notes": "Overall tourism attractiveness density metric"},
        {"Column_Name": "OSM_POI_Group_Diversity_Within_2km", "Data_Type": "Integer", "Feature_Group": "Composite", "Definition": "Number of distinct attraction group types (out of 4) present within 2km", "Calculation": "Count of groups with count > 0 from [Coastal_Asset, Nature_Asset, Cultural_Attraction, Tourism_Activity]", "Unit": "Count", "Valid_Range": "0 to 4", "Missing_Value_Policy": "0", "Source": "OpenStreetMap", "Available_At_Training": True, "Available_At_Tier1_Inference": False, "Available_At_Tier2_Inference": True, "Available_At_GPS_Inference": True, "Notes": "4 = all major tourism groups present; 0 = Emerging zone"},
        {"Column_Name": "Tourism_Demand_Score", "Data_Type": "Float", "Feature_Group": "Composite", "Definition": "Continuous 0-100 composite score measuring local tourism environment richness", "Calculation": "Weighted sum of POI group counts within 2km (Coastal*10 + Activity*8 + Nature*5 + Cultural*5 + Transport*3 + Amenity*1), capped at 100", "Unit": "Score (0-100)", "Valid_Range": "0.0 to 100.0", "Missing_Value_Policy": "0.0", "Source": "Pipeline Derived (OSM)", "Available_At_Training": True, "Available_At_Tier1_Inference": True, "Available_At_Tier2_Inference": True, "Available_At_GPS_Inference": True, "Notes": "ML regression target, stratification variable, or continuous feature. 0 = pure control location."},
        {"Column_Name": "Tourism_Tier", "Data_Type": "String", "Feature_Group": "Location Profile", "Definition": "Sampling frame declared location tourism status", "Calculation": "Direct mapping from town_sampling_frame.csv", "Unit": "N/A", "Valid_Range": "Active, Emerging, Control", "Missing_Value_Policy": "Active (default)", "Source": "Sampling Frame", "Available_At_Training": True, "Available_At_Tier1_Inference": True, "Available_At_Tier2_Inference": True, "Available_At_GPS_Inference": True, "Notes": "Controls ML dataset balancing and DSS sub-zone inclusion. 'Control' = non-tourism baseline."},
        {"Column_Name": "Non_Tourism_Control", "Data_Type": "Boolean", "Feature_Group": "Location Profile", "Definition": "Flag identifying business as belonging to non-tourism control location", "Calculation": "Location_Type == 'Control'", "Unit": "N/A", "Valid_Range": "True/False", "Missing_Value_Policy": "False", "Source": "Pipeline Derived", "Available_At_Training": True, "Available_At_Tier1_Inference": True, "Available_At_Tier2_Inference": True, "Available_At_GPS_Inference": True, "Notes": "Used to filter control group records in ML workflows"},
        {"Column_Name": "Sub_Zone_ID", "Data_Type": "String", "Feature_Group": "Sub-Zone", "Definition": "Empirical sub-zone cluster identifier within location", "Calculation": "Metric KMeans spatial clustering (EPSG:5234 Sri Lanka Metric Grid)", "Unit": "N/A", "Valid_Range": "T001_SZ01-T999_SZ03", "Missing_Value_Policy": "Required", "Source": "Pipeline Derived", "Available_At_Training": True, "Available_At_Tier1_Inference": False, "Available_At_Tier2_Inference": True, "Available_At_GPS_Inference": True, "Notes": "Tier 2 DSS cluster key"},
        {"Column_Name": "Sub_Zone_Type", "Data_Type": "String", "Feature_Group": "Sub-Zone", "Definition": "Adaptive semantic classification based on dominant tourism zone type characteristics", "Calculation": "Priority rules evaluated in order: Coastal_Beach_Strip > Town_Transport_Centre > Heritage_Cultural_Core > Eco_Nature_Zone > Tourism_Activity_Hub > Inland_or_Mixed", "Unit": "N/A", "Valid_Range": "Coastal_Beach_Strip, Town_Transport_Centre, Heritage_Cultural_Core, Eco_Nature_Zone, Tourism_Activity_Hub, Inland_or_Mixed, Whole_Location", "Missing_Value_Policy": "Required", "Source": "Pipeline Derived", "Available_At_Training": True, "Available_At_Tier1_Inference": False, "Available_At_Tier2_Inference": True, "Available_At_GPS_Inference": True, "Notes": "Drives adaptive DSS option cards shown to user per location type"}
    ]
    return pd.DataFrame(dict_records)


def export_osm_poi_enriched_outputs(
    enriched_df: pd.DataFrame,
    poi_master_df: pd.DataFrame,
    dss_lookup_df: pd.DataFrame,
    subzone_records: Optional[List[Dict[str, Any]]] = None,
    config_path: Path = Path("config/osm_poi_taxonomy.yaml")
) -> Dict[str, Path]:
    """
    Exports all four required OSM output files plus single unified GeoJSON file.
    """
    with open(config_path, "r", encoding="utf-8") as f:
        config = yaml.safe_load(f)

    attr_cfg = config.get("attribution", {})

    output_dir = Path("output")
    output_dir.mkdir(parents=True, exist_ok=True)

    # Standardize metadata provenance on enriched dataset
    run_id = f"RUN-OSM-{datetime.now().strftime('%Y%m%d-%H%M%S')}"
    calc_at = datetime.now().isoformat()

    enriched_df["Pipeline_Run_ID"] = run_id
    enriched_df["Feature_Calculation_At"] = calc_at
    enriched_df["OSM_Attribution_Text"] = attr_cfg.get("attribution_text", "© OpenStreetMap contributors")
    enriched_df["Data_Quality_Flag"] = "Good"

    # Ensure standardized identifier and location headers exist
    enriched_df["Location_ID"] = enriched_df["Assigned_Town_ID"] if "Assigned_Town_ID" in enriched_df.columns else enriched_df.get("Town_ID", "")
    enriched_df["Location_Name"] = enriched_df["Tourism_Location_Label"] if "Tourism_Location_Label" in enriched_df.columns else enriched_df.get("Town", "")
    enriched_df["District_Name"] = enriched_df.get("District", "")
    enriched_df["Business_ID"] = enriched_df["Google_Place_ID"] if "Google_Place_ID" in enriched_df.columns else enriched_df.get("Case_ID", "")
    enriched_df["Attribution_Text"] = attr_cfg.get("attribution_text", "© OpenStreetMap contributors, available under the Open Database License (ODbL)")
    enriched_df["OSM_Attribution_Text"] = attr_cfg.get("attribution_text", "© OpenStreetMap contributors, available under the Open Database License (ODbL)")
    enriched_df["OSM_Data_License"] = attr_cfg.get("data_license", "ODbL 1.0")

    # Define paths
    p_master = output_dir / "osm_tourism_poi_master.csv"
    p_business = output_dir / "business_level_osm_poi_enriched_dataset.csv"
    p_lookup = output_dir / "sub_zone_dss_lookup_osm.csv"
    p_dict = output_dir / "business_level_osm_poi_enriched_data_dictionary.csv"

    # Select clean streamlined columns for POI master CSV
    poi_clean_cols = [
        c for c in [
            "OSM_UID", "OSM_Element_Type", "POI_Name", "POI_Group", "POI_Subtype",
            "Location_ID", "Location_Name", "Latitude", "Longitude",
            "Attribution_Text", "OSM_Data_License"
        ] if c in poi_master_df.columns
    ]
    poi_export_df = poi_master_df[poi_clean_cols] if poi_clean_cols else poi_master_df

    # Select clean streamlined columns for Enriched Business CSV
    # Schema is GENERALIZED — same columns regardless of location type
    # (Coastal, Hill Country, Heritage, Urban, Emerging)
    biz_clean_cols = [
        c for c in [
            # --- Identifiers ---
            "Business_ID", "Business_Name", "SME_Category",
            "Location_ID", "Location_Name", "District",
            "Latitude", "Longitude",
            # --- Ratings & Competition ---
            "Google_Rating", "Google_Review_Count",
            "Same_Type_Competitor_Count_2km", "Same_Type_Competitor_Count_5km",
            # --- Physical Access ---
            "Distance_to_Bus_Station_m", "Distance_to_Main_Road_m",
            # --- GROUP 1: Coastal_Asset ---
            "Distance_To_Nearest_Coastal_Asset_m",
            "Coastal_Asset_Count_Within_2km", "Coastal_Asset_Count_Within_5km",
            # --- GROUP 2: Nature_Asset ---
            "Distance_To_Nearest_Nature_Asset_m",
            "Nature_Asset_Count_Within_2km", "Nature_Asset_Count_Within_5km",
            "Nature_Asset_Diversity_Within_2km",
            # --- GROUP 3: Cultural_Attraction ---
            "Distance_To_Nearest_Cultural_Attraction_m",
            "Cultural_Attraction_Count_Within_2km", "Cultural_Attraction_Count_Within_5km",
            "Cultural_Attraction_Diversity_Within_2km",
            # --- GROUP 4: Tourism_Activity ---
            "Distance_To_Nearest_Tourism_Activity_m",
            "Tourism_Activity_Count_Within_2km", "Tourism_Activity_Count_Within_5km",
            "Tourism_Activity_Diversity_Within_2km",
            # --- GROUP 5: Transport_Access ---
            "Distance_To_Nearest_Transport_Hub_m",
            "Transport_Hub_Count_Within_2km",
            # --- GROUP 6: Visitor_Amenity ---
            "Visitor_Amenity_Count_Within_2km", "Visitor_Amenity_Count_Within_5km",
            "Visitor_Amenity_Diversity_Within_2km",
            # --- Composite & Location Profile ---
            "Total_Tourism_POI_Count_Within_2km",
            "OSM_POI_Group_Diversity_Within_2km",
            "Tourism_Demand_Score",
            "Tourism_Tier",
            "Location_Type",
            # --- Sub-Zone Assignment ---
            "Sub_Zone_ID", "Sub_Zone_Type", "Sub_Zone_Label",
            # --- ODbL Attribution ---
            "Attribution_Text", "OSM_Data_License"
        ] if c in enriched_df.columns
    ]
    biz_export_df = enriched_df[biz_clean_cols] if biz_clean_cols else enriched_df

    poi_export_df.to_csv(p_master, index=False)
    biz_export_df.to_csv(p_business, index=False)
    dss_lookup_df.to_csv(p_lookup, index=False)

    data_dict_df = generate_osm_data_dictionary()
    data_dict_df.to_csv(p_dict, index=False)

    # Export single unified GeoJSON file
    p_geojson = output_dir / "tourism_sme_poi_unified_spatial_dataset.geojson"
    GeoJSONExporter.export_unified_geojson(
        enriched_business_df=enriched_df,
        poi_master_df=poi_master_df,
        dss_lookup_df=dss_lookup_df,
        subzone_records=subzone_records,
        boundaries_geojson_path=output_dir / "selected_tourism_location_boundaries.geojson",
        output_path=p_geojson
    )

    return {
        "poi_master": p_master,
        "business_enriched": p_business,
        "dss_lookup": p_lookup,
        "data_dictionary": p_dict,
        "unified_geojson": p_geojson
    }
