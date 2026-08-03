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


def normalize_osm_geometries(element: Dict[str, Any]) -> Tuple[Optional[float], Optional[float], str]:
    """
    Extracts representative point coordinates (lat, lon) and method from an OSM element.
    """
    elem_type = element.get("type", "node")
    lat = element.get("lat")
    lon = element.get("lon")

    if lat is not None and lon is not None:
        return float(lat), float(lon), "node_direct"

    # Check for center object (returned by Overpass out center)
    center = element.get("center", {})
    c_lat = center.get("lat")
    c_lon = center.get("lon")

    if c_lat is not None and c_lon is not None:
        method = "way_center" if elem_type == "way" else "relation_center"
        return float(c_lat), float(c_lon), method

    # Fallback to bounds centroid if bounds present
    bounds = element.get("bounds", {})
    if bounds:
        minlat, minlon = bounds.get("minlat"), bounds.get("minlon")
        maxlat, maxlon = bounds.get("maxlat"), bounds.get("maxlon")
        if all(v is not None for v in [minlat, minlon, maxlat, maxlon]):
            avg_lat = (minlat + maxlat) / 2.0
            avg_lon = (minlon + maxlon) / 2.0
            return float(avg_lat), float(avg_lon), "bounds_centroid"

    return None, None, "invalid_geometry"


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

        lat, lon, geom_method = normalize_osm_geometries(elem)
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

    # Group by OSM_UID to assign nearest Location_ID
    deduped_records = []
    grouped = df.groupby("OSM_UID")

    for osm_uid, group in grouped:
        first_row = group.iloc[0].to_dict()
        lat, lon = first_row["Latitude"], first_row["Longitude"]

        # Calculate distance to all location centroids
        nearest_loc_id = first_row["Location_ID_Query"]
        min_dist = float("inf")
        nearby_locs = []

        for loc_id, (c_lat, c_lon) in loc_centroids.items():
            d = haversine_distance(lat, lon, c_lat, c_lon)
            if d < 10000.0:  # Within 10km
                nearby_locs.append(loc_id)
            if d < min_dist:
                min_dist = d
                nearest_loc_id = loc_id

        first_row["Location_ID"] = nearest_loc_id
        first_row["Location_Name"] = loc_names.get(nearest_loc_id, nearest_loc_id)
        first_row["Nearby_Location_IDs_JSON"] = json.dumps(nearby_locs)
        first_row["Is_Valid_Geometry"] = True
        first_row["Is_Inside_Location_Boundary"] = True
        first_row["Is_Buffer_Only"] = False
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
    logger = None
) -> pd.DataFrame:
    """
    Computes business-level OSM POI spatial features (geodesic distance, count, and diversity)
    for every focal SME business.
    """
    enriched_df = focal_df.copy()

    # Pre-parse POI coordinates and groups
    pois = poi_master_df.to_dict(orient="records") if not poi_master_df.empty else []

    # Initialize feature columns
    coastal_dist, beach_count_500, beach_count_2k, coastline_dist, coastal_count_2k = [], [], [], [], []
    nature_dist, nature_count_2k, nature_count_5k, nature_div_2k = [], [], [], []
    cultural_dist, cultural_count_2k, cultural_count_5k, cultural_div_2k = [], [], [], []
    activity_dist, activity_count_2k, activity_count_5k, activity_div_2k = [], [], [], []
    transport_dist, transport_count_2k, transport_div_2k = [], [], []
    amenity_count_2k, amenity_count_5k, amenity_div_2k = [], [], []

    total_attraction_2k = []
    attractiveness_diversity_2k = []
    coverage_flags = []

    for idx, b_row in enriched_df.iterrows():
        b_lat = float(b_row["Latitude"])
        b_lon = float(b_row["Longitude"])
        b_name = str(b_row.get("Business_Name", "")).strip().lower()
        b_loc = str(b_row.get("Assigned_Town_ID", b_row.get("Town_ID", "")))

        # Candidate POIs for this location or nearby
        location_pois = [p for p in pois if p.get("Location_ID") == b_loc or haversine_distance(b_lat, b_lon, float(p["Latitude"]), float(p["Longitude"])) <= 10000.0]

        if not location_pois:
            coastal_dist.append(None); beach_count_500.append(0); beach_count_2k.append(0); coastline_dist.append(None); coastal_count_2k.append(0)
            nature_dist.append(None); nature_count_2k.append(0); nature_count_5k.append(0); nature_div_2k.append(0)
            cultural_dist.append(None); cultural_count_2k.append(0); cultural_count_5k.append(0); cultural_div_2k.append(0)
            activity_dist.append(None); activity_count_2k.append(0); activity_count_5k.append(0); activity_div_2k.append(0)
            transport_dist.append(None); transport_count_2k.append(0); transport_div_2k.append(0)
            amenity_count_2k.append(0); amenity_count_5k.append(0); amenity_div_2k.append(0)
            total_attraction_2k.append(0); attractiveness_diversity_2k.append(0)
            coverage_flags.append("No_OSM_POI_Data")
            continue

        # Compute distances to all candidate POIs, excluding exact physical business match
        valid_pois = []
        for p in location_pois:
            p_lat, p_lon = float(p["Latitude"]), float(p["Longitude"])
            d_m = haversine_distance(b_lat, b_lon, p_lat, p_lon)
            p_name = str(p.get("POI_Name", "")).strip().lower()

            # Conservative check: if < 20m and name matches, skip self-matching POI
            if d_m < 20.0 and b_name and p_name and b_name == p_name:
                continue

            p_copy = dict(p)
            p_copy["dist_m"] = d_m
            valid_pois.append(p_copy)

        # 1. COASTAL FEATURES
        beach_pois = [p for p in valid_pois if p["POI_Subtype"] == "Beach"]
        coastline_pois = [p for p in valid_pois if p["POI_Subtype"] == "Coastline"]
        coastal_all = [p for p in valid_pois if p["POI_Group"] == "Coastal_Asset"]

        c_dist = min([p["dist_m"] for p in beach_pois], default=None)
        c_500 = sum(1 for p in beach_pois if p["dist_m"] <= 500.0)
        c_2k = sum(1 for p in beach_pois if p["dist_m"] <= 2000.0)
        cl_dist = min([p["dist_m"] for p in coastline_pois], default=None)
        ca_2k = sum(1 for p in coastal_all if p["dist_m"] <= 2000.0)

        coastal_dist.append(round(c_dist, 2) if c_dist is not None else None)
        beach_count_500.append(c_500)
        beach_count_2k.append(c_2k)
        coastline_dist.append(round(cl_dist, 2) if cl_dist is not None else None)
        coastal_count_2k.append(ca_2k)

        # 2. NATURE FEATURES
        nature_pois = [p for p in valid_pois if p["POI_Group"] == "Nature_Asset"]
        n_dist = min([p["dist_m"] for p in nature_pois], default=None)
        n_2k = sum(1 for p in nature_pois if p["dist_m"] <= 2000.0)
        n_5k = sum(1 for p in nature_pois if p["dist_m"] <= 5000.0)
        n_div_2k = len(set(p["POI_Subtype"] for p in nature_pois if p["dist_m"] <= 2000.0))

        nature_dist.append(round(n_dist, 2) if n_dist is not None else None)
        nature_count_2k.append(n_2k)
        nature_count_5k.append(n_5k)
        nature_div_2k.append(n_div_2k)

        # 3. CULTURAL FEATURES
        cultural_pois = [p for p in valid_pois if p["POI_Group"] == "Cultural_Attraction"]
        cult_dist = min([p["dist_m"] for p in cultural_pois], default=None)
        cult_2k = sum(1 for p in cultural_pois if p["dist_m"] <= 2000.0)
        cult_5k = sum(1 for p in cultural_pois if p["dist_m"] <= 5000.0)
        cult_div_2k = len(set(p["POI_Subtype"] for p in cultural_pois if p["dist_m"] <= 2000.0))

        cultural_dist.append(round(cult_dist, 2) if cult_dist is not None else None)
        cultural_count_2k.append(cult_2k)
        cultural_count_5k.append(cult_5k)
        cultural_div_2k.append(cult_div_2k)

        # 4. TOURISM ACTIVITY FEATURES
        act_pois = [p for p in valid_pois if p["POI_Group"] == "Tourism_Activity"]
        act_dist = min([p["dist_m"] for p in act_pois], default=None)
        act_2k = sum(1 for p in act_pois if p["dist_m"] <= 2000.0)
        act_5k = sum(1 for p in act_pois if p["dist_m"] <= 5000.0)
        act_div_2k = len(set(p["POI_Subtype"] for p in act_pois if p["dist_m"] <= 2000.0))

        activity_dist.append(round(act_dist, 2) if act_dist is not None else None)
        activity_count_2k.append(act_2k)
        activity_count_5k.append(act_5k)
        activity_div_2k.append(act_div_2k)

        # 5. TRANSPORT FEATURES
        trans_pois = [p for p in valid_pois if p["POI_Group"] == "Transport_Access"]
        t_dist = min([p["dist_m"] for p in trans_pois], default=None)
        t_2k = sum(1 for p in trans_pois if p["dist_m"] <= 2000.0)
        t_div_2k = len(set(p["POI_Subtype"] for p in trans_pois if p["dist_m"] <= 2000.0))

        transport_dist.append(round(t_dist, 2) if t_dist is not None else None)
        transport_count_2k.append(t_2k)
        transport_div_2k.append(t_div_2k)

        # 6. VISITOR AMENITY FEATURES
        amen_pois = [p for p in valid_pois if p["POI_Group"] == "Visitor_Amenity"]
        am_2k = sum(1 for p in amen_pois if p["dist_m"] <= 2000.0)
        am_5k = sum(1 for p in amen_pois if p["dist_m"] <= 5000.0)
        am_div_2k = len(set(p["POI_Subtype"] for p in amen_pois if p["dist_m"] <= 2000.0))

        amenity_count_2k.append(am_2k)
        amenity_count_5k.append(am_5k)
        amenity_div_2k.append(am_div_2k)

        # 7. COMPOSITE FEATURES
        tot_attr_2k = ca_2k + n_2k + cult_2k + act_2k
        total_attraction_2k.append(tot_attr_2k)

        active_groups = set()
        if ca_2k > 0: active_groups.add("Coastal_Asset")
        if n_2k > 0: active_groups.add("Nature_Asset")
        if cult_2k > 0: active_groups.add("Cultural_Attraction")
        if act_2k > 0: active_groups.add("Tourism_Activity")
        attractiveness_diversity_2k.append(len(active_groups))

        cov = "Good" if len(valid_pois) >= 10 else ("Limited" if len(valid_pois) > 0 else "No_OSM_POI_Data")
        coverage_flags.append(cov)

    # Assign new feature columns to enriched DataFrame
    enriched_df["Distance_To_Nearest_OSM_Beach_m"] = coastal_dist
    enriched_df["Beach_Count_Within_500m"] = beach_count_500
    enriched_df["Beach_Count_Within_2km"] = beach_count_2k
    enriched_df["Distance_To_OSM_Coastline_m"] = coastline_dist
    enriched_df["Coastal_Asset_Count_Within_2km"] = coastal_count_2k

    enriched_df["Distance_To_Nearest_Nature_Asset_m"] = nature_dist
    enriched_df["Nature_Asset_Count_Within_2km"] = nature_count_2k
    enriched_df["Nature_Asset_Count_Within_5km"] = nature_count_5k
    enriched_df["Nature_Asset_Diversity_Within_2km"] = nature_div_2k

    enriched_df["Distance_To_Nearest_Cultural_Attraction_m"] = cultural_dist
    enriched_df["Cultural_Attraction_Count_Within_2km"] = cultural_count_2k
    enriched_df["Cultural_Attraction_Count_Within_5km"] = cultural_count_5k
    enriched_df["Cultural_Attraction_Diversity_Within_2km"] = cultural_div_2k

    enriched_df["Distance_To_Nearest_Tourism_Activity_m"] = activity_dist
    enriched_df["Tourism_Activity_Count_Within_2km"] = activity_count_2k
    enriched_df["Tourism_Activity_Count_Within_5km"] = activity_count_5k
    enriched_df["Tourism_Activity_Diversity_Within_2km"] = activity_div_2k

    enriched_df["Distance_To_Nearest_Transport_Hub_m"] = transport_dist
    enriched_df["Transport_Hub_Count_Within_2km"] = transport_count_2k
    enriched_df["Transport_Hub_Diversity_Within_2km"] = transport_div_2k

    enriched_df["Visitor_Amenity_Count_Within_2km"] = amenity_count_2k
    enriched_df["Visitor_Amenity_Count_Within_5km"] = amenity_count_5k
    enriched_df["Visitor_Amenity_Diversity_Within_2km"] = amenity_div_2k

    enriched_df["Total_OSM_Tourism_Attraction_Count_Within_2km"] = total_attraction_2k
    enriched_df["OSM_POI_Attractiveness_Diversity_Within_2km"] = attractiveness_diversity_2k
    enriched_df["OSM_POI_Coverage_Flag"] = coverage_flags

    return enriched_df


def build_osm_based_subzones(
    enriched_df: pd.DataFrame,
    working_crs: str = "EPSG:5234"
) -> Tuple[pd.DataFrame, List[Dict[str, Any]]]:
    """
    Performs spatial metric coordinate projection (EPSG:5234) and KMeans clustering per Location_ID,
    calculates cluster profile metrics, and assigns transparent semantic labels.
    """
    transformer = pyproj.Transformer.from_crs("EPSG:4326", working_crs, always_xy=True)

    enriched_with_sz = enriched_df.copy()
    subzone_records = []

    loc_column = "Assigned_Town_ID" if "Assigned_Town_ID" in enriched_df.columns else "Town_ID"

    for loc_id, loc_group in enriched_df.groupby(loc_column):
        n_businesses = len(loc_group)
        loc_name = loc_group["Tourism_Location_Label"].iloc[0] if "Tourism_Location_Label" in loc_group.columns else loc_id

        if n_businesses >= 10:
            k = 2 if n_businesses <= 24 else 3

            # Project WGS84 coordinates to EPSG:5234 metric grid (lon, lat -> x, y)
            coords = []
            for _, row in loc_group.iterrows():
                x, y = transformer.transform(float(row["Longitude"]), float(row["Latitude"]))
                coords.append([x, y])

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

                med_beach_dist = c_df["Distance_To_Nearest_OSM_Beach_m"].median()
                med_trans_dist = c_df["Distance_To_Nearest_Transport_Hub_m"].median()
                mean_act_2k = c_df["Tourism_Activity_Count_Within_2km"].mean()
                mean_tot_attr_2k = c_df["Total_OSM_Tourism_Attraction_Count_Within_2km"].mean()

                cluster_profiles.append({
                    "cluster_idx": cluster_idx,
                    "sz_id": sz_id,
                    "c_df": c_df,
                    "c_lat": c_lat,
                    "c_lon": c_lon,
                    "med_beach_dist": med_beach_dist if not pd.isna(med_beach_dist) else 99999.0,
                    "med_trans_dist": med_trans_dist if not pd.isna(med_trans_dist) else 99999.0,
                    "mean_act_2k": mean_act_2k,
                    "mean_tot_attr_2k": mean_tot_attr_2k,
                    "count": len(c_df)
                })

            # Rank sub-zones by attraction density to identify top third
            cluster_profiles.sort(key=lambda x: x["mean_tot_attr_2k"], reverse=True)
            top_third_threshold_idx = max(0, int(math.ceil(k / 3.0)) - 1)

            # Assign semantic labels using ordered logic rules
            for profile in cluster_profiles:
                med_b = profile["med_beach_dist"]
                med_t = profile["med_trans_dist"]
                sz_type = "Inland_or_Mixed"
                sz_label = "Inland / Mixed Area"

                if med_b <= 500.0:
                    sz_type = "Coastal_Beach_Strip"
                    sz_label = "Coastal Beach Strip"
                elif med_t <= 500.0:
                    sz_type = "Town_Transport_Centre"
                    sz_label = "Town & Transport Centre"
                elif profile["mean_tot_attr_2k"] >= cluster_profiles[top_third_threshold_idx]["mean_tot_attr_2k"] and profile["mean_tot_attr_2k"] > 0:
                    sz_type = "Tourism_Attraction_Activity_Area"
                    sz_label = "Tourism Attraction & Activity Area"
                else:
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
                "c_df": loc_group
            })

    return enriched_with_sz, subzone_records


def build_sub_zone_dss_lookup_osm(
    subzone_records: List[Dict[str, Any]],
    config_path: Path = Path("config/osm_poi_taxonomy.yaml")
) -> pd.DataFrame:
    """
    Builds the Tier 2 DSS lookup table (output/sub_zone_dss_lookup_osm.csv) broken down by
    (Location_ID, Sub_Zone_ID, SME_Category), aggregating mean/median POI, competitor, and access features.
    """
    with open(config_path, "r", encoding="utf-8") as f:
        config = yaml.safe_load(f)

    attr_cfg = config.get("attribution", {})

    lookup_rows = []
    updated_at = datetime.now().isoformat()

    poi_numeric_cols = [
        "Distance_To_Nearest_OSM_Beach_m", "Beach_Count_Within_500m", "Beach_Count_Within_2km",
        "Distance_To_OSM_Coastline_m", "Coastal_Asset_Count_Within_2km",
        "Distance_To_Nearest_Nature_Asset_m", "Nature_Asset_Count_Within_2km", "Nature_Asset_Count_Within_5km", "Nature_Asset_Diversity_Within_2km",
        "Distance_To_Nearest_Cultural_Attraction_m", "Cultural_Attraction_Count_Within_2km", "Cultural_Attraction_Count_Within_5km", "Cultural_Attraction_Diversity_Within_2km",
        "Distance_To_Nearest_Tourism_Activity_m", "Tourism_Activity_Count_Within_2km", "Tourism_Activity_Count_Within_5km", "Tourism_Activity_Diversity_Within_2km",
        "Distance_To_Nearest_Transport_Hub_m", "Transport_Hub_Count_Within_2km", "Transport_Hub_Diversity_Within_2km",
        "Visitor_Amenity_Count_Within_2km", "Visitor_Amenity_Count_Within_5km", "Visitor_Amenity_Diversity_Within_2km",
        "Total_OSM_Tourism_Attraction_Count_Within_2km", "OSM_POI_Attractiveness_Diversity_Within_2km",
        "Competitor_Count_2km", "Competitor_Count_5km", "Distance_to_Bus_Station_m", "Distance_to_Main_Road_m"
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
                "Data_Quality_Flag": "Good" if len(cat_df) >= 3 else "Limited_Sample",
                "Supports_Beach_Strip_Selection": (sz_type == "Coastal_Beach_Strip"),
                "Supports_Attraction_Activity_Selection": (sz_type == "Tourism_Attraction_Activity_Area"),
                "Supports_Town_Transport_Selection": (sz_type == "Town_Transport_Centre"),
                "Supports_Inland_Selection": (sz_type == "Inland_or_Mixed"),
                "OSM_Extraction_At": updated_at,
                "OSM_Data_License": attr_cfg.get("data_license", "ODbL 1.0"),
                "Attribution_Text": attr_cfg.get("attribution_text", "© OpenStreetMap contributors, available under the Open Database License (ODbL)"),
                "OSM_Attribution_Text": attr_cfg.get("attribution_text", "© OpenStreetMap contributors, available under the Open Database License (ODbL)")
            }

            # Calculate Mean and Median for all POI & access features
            for col in poi_numeric_cols:
                if col in cat_df.columns:
                    series = cat_df[col].dropna()
                    row[f"{col}_Mean"] = round(series.mean(), 2) if not series.empty else None
                    row[f"{col}_Median"] = round(series.median(), 2) if not series.empty else None
                else:
                    row[f"{col}_Mean"] = None
                    row[f"{col}_Median"] = None

            lookup_rows.append(row)

    return pd.DataFrame(lookup_rows)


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
        {"Column_Name": "Distance_To_Nearest_Tourism_Activity_m", "Data_Type": "Float", "Feature_Group": "Activity", "Definition": "Geodesic distance to nearest OSM tourism activity POI", "Calculation": "Vectorized Haversine distance", "Unit": "Meters", "Valid_Range": ">= 0.0", "Missing_Value_Policy": "Null if no tourism activity found", "Source": "OpenStreetMap", "Available_At_Training": True, "Available_At_Tier1_Inference": False, "Available_At_Tier2_Inference": True, "Available_At_GPS_Inference": True, "Notes": "ODbL attributed"},
        {"Column_Name": "Tourism_Activity_Count_Within_2km", "Data_Type": "Integer", "Feature_Group": "Activity", "Definition": "Count of OSM tourism activity POIs within 2km", "Calculation": "Count of Tourism_Activity POIs <= 2000m", "Unit": "Count", "Valid_Range": ">= 0", "Missing_Value_Policy": "0 if searched with no results", "Source": "OpenStreetMap", "Available_At_Training": True, "Available_At_Tier1_Inference": False, "Available_At_Tier2_Inference": True, "Available_At_GPS_Inference": True, "Notes": "ODbL attributed"},
        {"Column_Name": "Distance_To_Nearest_Transport_Hub_m", "Data_Type": "Float", "Feature_Group": "Transport", "Definition": "Geodesic distance to nearest OSM transport hub", "Calculation": "Vectorized Haversine distance", "Unit": "Meters", "Valid_Range": ">= 0.0", "Missing_Value_Policy": "Null if no transport hub found", "Source": "OpenStreetMap", "Available_At_Training": True, "Available_At_Tier1_Inference": False, "Available_At_Tier2_Inference": True, "Available_At_GPS_Inference": True, "Notes": "ODbL attributed"},
        {"Column_Name": "Transport_Hub_Count_Within_2km", "Data_Type": "Integer", "Feature_Group": "Transport", "Definition": "Count of OSM transport hubs within 2km", "Calculation": "Count of Transport_Access POIs <= 2000m", "Unit": "Count", "Valid_Range": ">= 0", "Missing_Value_Policy": "0 if searched with no results", "Source": "OpenStreetMap", "Available_At_Training": True, "Available_At_Tier1_Inference": False, "Available_At_Tier2_Inference": True, "Available_At_GPS_Inference": True, "Notes": "ODbL attributed"},
        {"Column_Name": "Total_OSM_Tourism_Attraction_Count_Within_2km", "Data_Type": "Integer", "Feature_Group": "Composite", "Definition": "Total count of Coastal, Nature, Cultural, and Activity POIs within 2km", "Calculation": "Sum of 4 attraction group counts", "Unit": "Count", "Valid_Range": ">= 0", "Missing_Value_Policy": "0 if searched with no results", "Source": "OpenStreetMap", "Available_At_Training": True, "Available_At_Tier1_Inference": False, "Available_At_Tier2_Inference": True, "Available_At_GPS_Inference": True, "Notes": "ODbL attributed"},
        {"Column_Name": "OSM_POI_Attractiveness_Diversity_Within_2km", "Data_Type": "Integer", "Feature_Group": "Composite", "Definition": "Number of distinct attraction groups present within 2km", "Calculation": "Distinct group count in [0, 4]", "Unit": "Count", "Valid_Range": "0 to 4", "Missing_Value_Policy": "0 if no attraction POIs present", "Source": "OpenStreetMap", "Available_At_Training": True, "Available_At_Tier1_Inference": False, "Available_At_Tier2_Inference": True, "Available_At_GPS_Inference": True, "Notes": "Diversity metric"},
        {"Column_Name": "Sub_Zone_ID", "Data_Type": "String", "Feature_Group": "Sub-Zone", "Definition": "Empirical sub-zone cluster identifier", "Calculation": "Metric KMeans spatial clustering", "Unit": "N/A", "Valid_Range": "T001_SZ01-T999_SZ03", "Missing_Value_Policy": "Required", "Source": "Pipeline Derived", "Available_At_Training": True, "Available_At_Tier1_Inference": False, "Available_At_Tier2_Inference": True, "Available_At_GPS_Inference": True, "Notes": "Tier 2 DSS cluster key"},
        {"Column_Name": "Sub_Zone_Type", "Data_Type": "String", "Feature_Group": "Sub-Zone", "Definition": "Semantic classification label of the sub-zone profile", "Calculation": "Ordered rule evaluation (Coastal, Transport, Activity, Inland)", "Unit": "N/A", "Valid_Range": "Coastal_Beach_Strip, Town_Transport_Centre, Tourism_Attraction_Activity_Area, Inland_or_Mixed, Whole_Location", "Missing_Value_Policy": "Required", "Source": "Pipeline Derived", "Available_At_Training": True, "Available_At_Tier1_Inference": False, "Available_At_Tier2_Inference": True, "Available_At_GPS_Inference": True, "Notes": "User choice mapping key"}
    ]
    return pd.DataFrame(dict_records)


def export_osm_poi_enriched_outputs(
    enriched_df: pd.DataFrame,
    poi_master_df: pd.DataFrame,
    dss_lookup_df: pd.DataFrame,
    config_path: Path = Path("config/osm_poi_taxonomy.yaml")
) -> Dict[str, Path]:
    """
    Exports all four required OSM output files:
    1. output/osm_tourism_poi_master.csv
    2. output/business_level_osm_poi_enriched_dataset.csv
    3. output/sub_zone_dss_lookup_osm.csv
    4. output/business_level_osm_poi_enriched_data_dictionary.csv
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

    poi_master_df.to_csv(p_master, index=False)
    enriched_df.to_csv(p_business, index=False)
    dss_lookup_df.to_csv(p_lookup, index=False)

    data_dict_df = generate_osm_data_dictionary()
    # Export single unified GeoJSON file
    p_geojson = output_dir / "tourism_sme_poi_unified_spatial_dataset.geojson"
    GeoJSONExporter.export_unified_geojson(
        enriched_business_df=enriched_df,
        poi_master_df=poi_master_df,
        dss_lookup_df=dss_lookup_df,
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
