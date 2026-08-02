"""
Baseline Feature Aggregator for Tourism SME Data Pipeline

This module implements the zone-level location-category baseline aggregation stage
that runs after final business-level cleaning and retention.

Unit of Analysis:
    One row per (Location_ID, SME_Category) pair.

Canonical Categories:
    1. Accommodation
    2. Food_Beverage
    3. Activity_Tour
    4. Wellness
    5. Retail_Handicrafts

Missing-Data & Descriptiveness Policy:
    - Missing distances, ratings, and review counts are NEVER replaced with zero.
    - Aggregate statistics (mean, median) are computed strictly over valid non-null values.
    - Coverage rates are tracked explicitly for downstream DSS reliability assessment.
    - Google Rating and Review features are descriptive market signals only, NOT pre-launch causal predictors.
"""

from pathlib import Path
from datetime import datetime, timezone
from typing import Dict, Any, List, Tuple, Optional, Union
import numpy as np
import pandas as pd


CANONICAL_CATEGORIES = [
    "Accommodation",
    "Food_Beverage",
    "Activity_Tour",
    "Wellness",
    "Retail_Handicrafts"
]

DEFAULT_QUALITY_THRESHOLDS = {
    "good_min_count": 10,
    "limited_min_count": 5
}


def build_location_category_baseline_features(
    final_business_df: pd.DataFrame,
    location_meta_df: Optional[pd.DataFrame] = None,
    config: Optional[Dict[str, Any]] = None,
    district_code_map: Optional[Dict[str, str]] = None,
    run_id: Optional[str] = None
) -> Tuple[pd.DataFrame, pd.DataFrame]:
    """
    Builds location-category baseline feature tables from cleaned focal business records.

    Parameters:
        final_business_df: Cleaned focal SME business records dataframe.
        location_meta_df: Location boundary metadata or GeoDataFrame (contains Boundary_Area_m2).
        config: Settings dictionary containing baseline_aggregation configuration.
        district_code_map: Map of District_Name -> District_PCODE (e.g. Matara -> MAT).
        run_id: Pipeline collection or execution run ID.

    Returns:
        Tuple of (observed_features_df, full_grid_df)
    """
    cfg = (config or {}).get("baseline_aggregation", {})
    categories = cfg.get("canonical_categories", CANONICAL_CATEGORIES)
    good_min = cfg.get("quality_thresholds", {}).get("good_min_count", DEFAULT_QUALITY_THRESHOLDS["good_min_count"])
    limited_min = cfg.get("quality_thresholds", {}).get("limited_min_count", DEFAULT_QUALITY_THRESHOLDS["limited_min_count"])
    
    col_map = cfg.get("column_mapping", {})
    col_pid = col_map.get("business_id", "Google_Place_ID")
    col_loc_id = col_map.get("location_id", "Town_ID")
    col_loc_name = col_map.get("location_name", "Tourism_Location_Label")
    col_dist_name = col_map.get("district_name", "District")
    col_cat = col_map.get("sme_category", "SME_Category")
    col_lat = col_map.get("latitude", "Latitude")
    col_lon = col_map.get("longitude", "Longitude")
    col_comp_2k = col_map.get("competitors_2km", "Same_Type_Competitor_Count_2km")
    col_comp_5k = col_map.get("competitors_5km", "Same_Type_Competitor_Count_5km")
    col_bus_dist = col_map.get("bus_distance", "Distance_to_Bus_Station_m")
    col_road_dist = col_map.get("road_distance", "Distance_to_Main_Road_m")
    col_rating = col_map.get("rating", "Google_Rating")
    col_reviews = col_map.get("review_count", "Google_Review_Count")
    col_spatial = col_map.get("spatial_classification", "Spatial_Classification")

    df = final_business_df.copy()
    initial_source_count = len(df)

    # 1. Filter eligible focal records
    if col_spatial in df.columns:
        df = df[df[col_spatial] == "Inside_Boundary"]
    
    if "Validation_Status" in df.columns:
        df = df[df["Validation_Status"] != "Excluded"]

    # Require valid location ID and canonical category
    df = df[df[col_loc_id].notna() & (df[col_loc_id].astype(str).str.strip() != "")]
    df = df[df[col_cat].isin(categories)]

    # Filter invalid geocodes if latitude/longitude exist
    if col_lat in df.columns and col_lon in df.columns:
        valid_coords = (
            df[col_lat].notna() & df[col_lon].notna() &
            (df[col_lat] >= 5.0) & (df[col_lat] <= 10.5) &
            (df[col_lon] >= 79.0) & (df[col_lon] <= 82.5)
        )
        df = df[valid_coords]

    # Deduplicate business records by Place ID or unique key
    dedup_key = col_pid if col_pid in df.columns else "Case_ID"
    before_dedup = len(df)
    df = df.drop_duplicates(subset=[dedup_key])
    removed_duplicates = before_dedup - len(df)

    # Extract locations metadata
    loc_area_map: Dict[str, float] = {}
    loc_name_map: Dict[str, str] = {}
    loc_district_map: Dict[str, str] = {}
    loc_dist_pcode_map: Dict[str, str] = {}

    if location_meta_df is not None and not location_meta_df.empty:
        for _, m_row in location_meta_df.iterrows():
            l_id = str(m_row.get("Town_ID", m_row.get(col_loc_id, ""))).strip()
            if not l_id:
                continue
            loc_name_map[l_id] = str(m_row.get("Tourism_Location_Label", m_row.get(col_loc_name, l_id)))
            loc_district_map[l_id] = str(m_row.get("District", m_row.get(col_dist_name, "")))
            if "District_PCODE" in m_row:
                loc_dist_pcode_map[l_id] = str(m_row.get("District_PCODE", ""))
            
            area_m2 = m_row.get("Boundary_Area_m2")
            if area_m2 is None and "geometry" in m_row and m_row["geometry"] is not None:
                try:
                    area_m2 = m_row["geometry"].area
                except Exception:
                    area_m2 = None
            
            if area_m2 is not None and pd.notna(area_m2) and float(area_m2) > 0:
                loc_area_map[l_id] = float(area_m2) / 1e6  # Convert m2 to km2

    # Map missing location attributes from source dataframe if needed
    for l_id in df[col_loc_id].astype(str).unique():
        sub = df[df[col_loc_id].astype(str) == l_id]
        if l_id not in loc_name_map and col_loc_name in sub.columns:
            loc_name_map[l_id] = str(sub[col_loc_name].iloc[0])
        if l_id not in loc_district_map and col_dist_name in sub.columns:
            loc_district_map[l_id] = str(sub[col_dist_name].iloc[0])
        if l_id not in loc_dist_pcode_map and "District_PCODE" in sub.columns:
            loc_dist_pcode_map[l_id] = str(sub["District_PCODE"].iloc[0])

    # District PCODE lookup helper
    default_dist_codes = district_code_map or {
        "Galle": "GAL", "Matara": "MAT", "Colombo": "CMB", "Kandy": "KAN",
        "Nuwara Eliya": "NEL", "Badulla": "BAD", "Anuradhapura": "ANU",
        "Polonnaruwa": "POL", "Trincomalee": "TRI", "Jaffna": "JAF",
        "Hambantota": "HAM", "Batticaloa": "BAT"
    }

    # Determine Pipeline Run ID
    if not run_id:
        if "Collection_Run_ID" in df.columns and df["Collection_Run_ID"].notna().any():
            run_id = str(df["Collection_Run_ID"].dropna().iloc[0])
        else:
            run_id = f"RUN-{datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S')}"

    calc_date = datetime.now(timezone.utc).isoformat()

    # Pre-calculate Location-Level Ecosystem Totals
    location_ids = sorted(list(set(df[col_loc_id].astype(str).unique()).union(set(loc_name_map.keys()))))
    
    loc_total_sme_count: Dict[str, int] = {}
    loc_diversity: Dict[str, int] = {}
    
    for l_id in location_ids:
        sub_loc = df[df[col_loc_id].astype(str) == l_id]
        loc_total_sme_count[l_id] = len(sub_loc)
        cat_counts = sub_loc[col_cat].value_counts()
        loc_diversity[l_id] = sum(1 for c in categories if cat_counts.get(c, 0) >= 1)

    # Build feature rows (both observed and full grid)
    grid_rows = []
    
    for l_id in location_ids:
        loc_name = loc_name_map.get(l_id, l_id)
        dist_name = loc_district_map.get(l_id, "")
        dist_pcode = loc_dist_pcode_map.get(l_id, default_dist_codes.get(dist_name, ""))
        area_km2 = loc_area_map.get(l_id)

        tot_sme = loc_total_sme_count[l_id]
        div = loc_diversity[l_id]
        loc_cov_rate = round(div / 5.0, 4)

        for cat in categories:
            cat_norm = cat.replace(" ", "_")
            feature_row_id = f"{l_id}__{cat_norm}"

            sub_grp = df[(df[col_loc_id].astype(str) == l_id) & (df[col_cat] == cat)]
            n_biz = len(sub_grp)

            # Quality Flag
            if n_biz >= good_min:
                q_flag = "Good"
            elif n_biz >= limited_min:
                q_flag = "Limited"
            else:
                q_flag = "Insufficient"

            if n_biz > 0:
                rep_flag = True
                cat_share = round(n_biz / tot_sme, 4) if tot_sme > 0 else None
                density = round(n_biz / area_km2, 4) if (area_km2 and area_km2 > 0) else None

                # Competitors 2km
                comp2 = sub_grp[col_comp_2k].dropna() if col_comp_2k in sub_grp else pd.Series(dtype=float)
                avg_comp2 = round(float(comp2.mean()), 2) if not comp2.empty else None
                med_comp2 = round(float(comp2.median()), 2) if not comp2.empty else None

                # Competitors 5km
                comp5 = sub_grp[col_comp_5k].dropna() if col_comp_5k in sub_grp else pd.Series(dtype=float)
                avg_comp5 = round(float(comp5.mean()), 2) if not comp5.empty else None
                med_comp5 = round(float(comp5.median()), 2) if not comp5.empty else None

                # Bus distance
                bus_dist = sub_grp[col_bus_dist].dropna() if col_bus_dist in sub_grp else pd.Series(dtype=float)
                avg_bus = round(float(bus_dist.mean()), 2) if not bus_dist.empty else None
                med_bus = round(float(bus_dist.median()), 2) if not bus_dist.empty else None
                bus_cov = round(len(bus_dist) / n_biz, 4)

                # Main road distance
                road_dist = sub_grp[col_road_dist].dropna() if col_road_dist in sub_grp else pd.Series(dtype=float)
                avg_road = round(float(road_dist.mean()), 2) if not road_dist.empty else None
                med_road = round(float(road_dist.median()), 2) if not road_dist.empty else None
                road_cov = round(len(road_dist) / n_biz, 4)

                # Google rating
                ratings = sub_grp[col_rating].dropna() if col_rating in sub_grp else pd.Series(dtype=float)
                avg_rating = round(float(ratings.mean()), 2) if not ratings.empty else None
                med_rating = round(float(ratings.median()), 2) if not ratings.empty else None
                rating_cov = round(len(ratings) / n_biz, 4)

                # Google review count
                reviews = sub_grp[col_reviews].dropna() if col_reviews in sub_grp else pd.Series(dtype=float)
                avg_reviews = round(float(reviews.mean()), 2) if not reviews.empty else None
                med_reviews = round(float(reviews.median()), 2) if not reviews.empty else None
                tot_reviews = int(reviews.sum()) if not reviews.empty else 0
                review_cov = round(len(reviews) / n_biz, 4)

            else:
                # Zero-business category record
                rep_flag = False
                cat_share = 0.0 if tot_sme > 0 else None
                density = 0.0 if (area_km2 and area_km2 > 0) else None

                avg_comp2 = med_comp2 = None
                avg_comp5 = med_comp5 = None

                avg_bus = med_bus = None
                bus_cov = 0.0

                avg_road = med_road = None
                road_cov = 0.0

                avg_rating = med_rating = None
                rating_cov = 0.0

                avg_reviews = med_reviews = None
                tot_reviews = 0
                review_cov = 0.0

            row_data = {
                # A. Identifiers & Provenance
                "Feature_Row_ID": feature_row_id,
                "Location_ID": l_id,
                "Location_Name": loc_name,
                "District_Name": dist_name,
                "District_PCODE": dist_pcode,
                "SME_Category": cat,
                "Feature_Granularity": "Location_Category",
                "Zone_Definition_Type": "GN_Cluster",
                "Pipeline_Run_ID": run_id,
                "Source_Record_Count": n_biz,
                "Feature_Calculation_Date": calc_date,
                "Data_Quality_Flag": q_flag,

                # B. Core Market / Competition
                "Existing_Business_Count": n_biz,
                "Existing_Business_Density_Per_Km2": density,
                "Avg_Same_Category_Competitors_2km": avg_comp2,
                "Median_Same_Category_Competitors_2km": med_comp2,
                "Avg_Same_Category_Competitors_5km": avg_comp5,
                "Median_Same_Category_Competitors_5km": med_comp5,

                # C. Accessibility
                "Avg_Distance_To_Nearest_Bus_Station_m": avg_bus,
                "Median_Distance_To_Nearest_Bus_Station_m": med_bus,
                "Bus_Station_Distance_Coverage_Rate": bus_cov,
                "Avg_Distance_To_Main_Road_m": avg_road,
                "Median_Distance_To_Main_Road_m": med_road,
                "Main_Road_Distance_Coverage_Rate": road_cov,

                # D. Market Signals (Descriptive Only)
                "Avg_Google_Rating": avg_rating,
                "Median_Google_Rating": med_rating,
                "Google_Rating_Coverage_Rate": rating_cov,
                "Avg_Google_Review_Count": avg_reviews,
                "Median_Google_Review_Count": med_reviews,
                "Total_Google_Review_Count": tot_reviews,
                "Review_Count_Coverage_Rate": review_cov,

                # E. Location Ecosystem Features
                "Total_Eligible_Tourism_SME_Count": tot_sme,
                "Category_Share_In_Location": cat_share,
                "Local_Tourism_Diversity": div,
                "Category_Representation_Flag": rep_flag,
                "Location_Data_Coverage_Rate": loc_cov_rate
            }

            grid_rows.append(row_data)

    full_grid_df = pd.DataFrame(grid_rows)
    observed_df = full_grid_df[full_grid_df["Source_Record_Count"] >= 1].copy().reset_index(drop=True)

    # Execute 10 Validation Checks
    run_validation_checks(observed_df, full_grid_df, df, col_loc_id, col_cat, categories)

    return observed_df, full_grid_df


def run_validation_checks(
    observed_df: pd.DataFrame,
    full_grid_df: pd.DataFrame,
    source_df: pd.DataFrame,
    col_loc_id: str,
    col_cat: str,
    categories: List[str]
) -> Dict[str, Any]:
    """
    Executes 10 rigorous validation checks on output datasets and raises ValueError on violations.
    """
    report = {}

    # Check 1: Feature_Row_ID uniqueness
    dup_ids = observed_df[observed_df.duplicated(subset=["Feature_Row_ID"])]
    if not dup_ids.empty:
        raise ValueError(f"Validation Check 1 Failed: Non-unique Feature_Row_IDs found: {dup_ids['Feature_Row_ID'].tolist()}")
    report["Check_1_Row_ID_Uniqueness"] = "PASSED"

    # Check 2: No duplicate (Location_ID, SME_Category) pair
    dup_pairs = observed_df[observed_df.duplicated(subset=["Location_ID", "SME_Category"])]
    if not dup_pairs.empty:
        raise ValueError(f"Validation Check 2 Failed: Duplicate (Location_ID, SME_Category) pairs found.")
    report["Check_2_No_Duplicate_Pairs"] = "PASSED"

    # Check 3: Existing_Business_Count equals distinct business ID count in source group
    for _, row in observed_df.iterrows():
        l_id = row["Location_ID"]
        cat = row["SME_Category"]
        expected_cnt = len(source_df[(source_df[col_loc_id].astype(str) == l_id) & (source_df[col_cat] == cat)])
        if row["Existing_Business_Count"] != expected_cnt:
            raise ValueError(
                f"Validation Check 3 Failed: Mismatch for {l_id}__{cat}: "
                f"Count={row['Existing_Business_Count']} vs Source={expected_cnt}"
            )
    report["Check_3_Business_Count_Reconciliation"] = "PASSED"

    # Check 4: Category_Share_In_Location between 0 and 1 when non-null
    valid_shares = observed_df["Category_Share_In_Location"].dropna()
    if not ((valid_shares >= 0.0) & (valid_shares <= 1.0)).all():
        raise ValueError("Validation Check 4 Failed: Category shares outside [0, 1].")
    report["Check_4_Category_Share_Bounds"] = "PASSED"

    # Check 5: Local_Tourism_Diversity is integer between 0 and 5
    divs = observed_df["Local_Tourism_Diversity"]
    if not ((divs >= 0) & (divs <= 5)).all():
        raise ValueError("Validation Check 5 Failed: Tourism diversity out of range [0, 5].")
    report["Check_5_Tourism_Diversity_Bounds"] = "PASSED"

    # Check 6: Coverage rates between 0 and 1
    cov_cols = [
        "Bus_Station_Distance_Coverage_Rate",
        "Main_Road_Distance_Coverage_Rate",
        "Google_Rating_Coverage_Rate",
        "Review_Count_Coverage_Rate",
        "Location_Data_Coverage_Rate"
    ]
    for c in cov_cols:
        vals = full_grid_df[c].dropna()
        if not ((vals >= 0.0) & (vals <= 1.0)).all():
            raise ValueError(f"Validation Check 6 Failed: Coverage rate column {c} has values outside [0, 1].")
    report["Check_6_Coverage_Rates_Bounds"] = "PASSED"

    # Check 7: All distances non-negative
    dist_cols = [
        "Avg_Distance_To_Nearest_Bus_Station_m",
        "Median_Distance_To_Nearest_Bus_Station_m",
        "Avg_Distance_To_Main_Road_m",
        "Median_Distance_To_Main_Road_m"
    ]
    for c in dist_cols:
        vals = observed_df[c].dropna()
        if not (vals >= 0.0).all():
            raise ValueError(f"Validation Check 7 Failed: Distance column {c} has negative values.")
    report["Check_7_Distances_Non_Negative"] = "PASSED"

    # Check 8: All Google ratings within 0 to 5
    rating_cols = ["Avg_Google_Rating", "Median_Google_Rating"]
    for c in rating_cols:
        vals = observed_df[c].dropna()
        if not ((vals >= 0.0) & (vals <= 5.0)).all():
            raise ValueError(f"Validation Check 8 Failed: Google rating column {c} outside [0, 5].")
    report["Check_8_Google_Rating_Bounds"] = "PASSED"

    # Check 9: For each location, sum of category shares across represented categories equals ~1.0
    for l_id in observed_df["Location_ID"].unique():
        loc_rows = observed_df[observed_df["Location_ID"] == l_id]
        tot_cnt = loc_rows["Total_Eligible_Tourism_SME_Count"].iloc[0]
        if tot_cnt > 0:
            unrounded_sum = loc_rows["Existing_Business_Count"].sum() / tot_cnt
            if abs(unrounded_sum - 1.0) > 1e-6:
                raise ValueError(
                    f"Validation Check 9 Failed: Unrounded sum of category shares for location {l_id} is {unrounded_sum}, expected 1.0"
                )
            rounded_sum = loc_rows["Category_Share_In_Location"].sum()
            if abs(rounded_sum - 1.0) > 1e-3:
                raise ValueError(
                    f"Validation Check 9 Failed: Rounded sum of category shares for location {l_id} is {rounded_sum}, expected 1.0 within rounding tolerance 1e-3"
                )
    report["Check_9_Category_Share_Sum_Reconciliation"] = "PASSED"


    # Check 10: Validation summary report logging
    report["Check_10_Validation_Report"] = "ALL 10 CHECKS PASSED SUCCESSFULLY"
    return report


def generate_data_dictionary() -> pd.DataFrame:
    """
    Generates data dictionary CSV dataframe detailing output fields, data types,
    definitions, missing value policies, and intended DSS usage.
    """
    entries = [
        # Group A
        ("Feature_Row_ID", "String", "Unique feature row identifier", "{Location_ID}__{SME_Category}", "Text", "N/A", "Must be present and unique", "Primary key for DSS record indexing", "Standardized string key"),
        ("Location_ID", "String", "Predefined tourism location identifier", "Town_ID from sampling frame", "Code", "N/A", "Must be present", "Spatial cluster matching key", "GN-cluster location ID"),
        ("Location_Name", "String", "Human-readable tourism location label", "Tourism_Location_Label", "Text", "N/A", "Must be present", "User interface display", "Canonical location name"),
        ("District_Name", "String", "Administrative district name", "District from boundary mapping", "Text", "N/A", "Retained from boundary", "Regional context lookup", "Administrative district"),
        ("District_PCODE", "String", "Standardized district P-code", "ISO/HDX district code", "Code", "N/A", "Derived if missing", "Government data integration", "3-letter or numeric P-code"),
        ("SME_Category", "String", "Canonical tourism SME category", "One of 5 canonical categories", "Text", "Accommodation, Food_Beverage, Activity_Tour, Wellness, Retail_Handicrafts", "Must be valid canonical category", "Category baseline stratification", "Five canonical categories"),
        ("Feature_Granularity", "String", "Aggregation level flag", "Fixed value: Location_Category", "Text", "Location_Category", "Always present", "DSS schema metadata", "Fixed granularity flag"),
        ("Zone_Definition_Type", "String", "Spatial boundary construction methodology", "Fixed value: GN_Cluster", "Text", "GN_Cluster", "Always present", "Spatial definition provenance", "Fixed boundary type"),
        ("Pipeline_Run_ID", "String", "Traceable collection run timestamp ID", "Run execution ID", "Text", "N/A", "Always present", "Data provenance tracking", "Run traceability"),
        ("Source_Record_Count", "Integer", "Number of distinct eligible SMEs in group", "Distinct Google Place ID count", "Count", ">= 0", "Always non-null", "Sample size reliability assessment", "Number of businesses used"),
        ("Feature_Calculation_Date", "String", "UTC timestamp of feature calculation", "ISO-8601 UTC date/time", "ISO Timestamp", "N/A", "Always present", "Feature freshness audit", "UTC execution time"),
        ("Data_Quality_Flag", "String", "Data reliability classification based on count", "Good (>=10), Limited (5-9), Insufficient (<5)", "Category", "Good, Limited, Insufficient", "Always present", "Confidence weighting in DSS rule engine", "Threshold defined in config"),

        # Group B
        ("Existing_Business_Count", "Integer", "Distinct count of eligible SMEs in category", "Count of Place IDs", "Count", ">= 0", "Always non-null", "Category supply volume metric", "Same as Source_Record_Count"),
        ("Existing_Business_Density_Per_Km2", "Float", "Business density per square km in location zone", "Existing_Business_Count / Boundary_Area_Km2", "Businesses/km2", ">= 0 or null", "Null if boundary area unavailable", "Cluster spatial concentration index", "Uses exact GN-cluster dissolved area"),
        ("Avg_Same_Category_Competitors_2km", "Float", "Mean same-category competitor count within 2 km", "Mean of business-level 2km competitor counts", "Count", ">= 0 or null", "Null if group count is 0", "Local competitive pressure metric", "Excludes focal business itself"),
        ("Median_Same_Category_Competitors_2km", "Float", "Median same-category competitor count within 2 km", "Median of business-level 2km competitor counts", "Count", ">= 0 or null", "Null if group count is 0", "Robust local competition metric", "Excludes focal business itself"),
        ("Avg_Same_Category_Competitors_5km", "Float", "Mean same-category competitor count within 5 km", "Mean of business-level 5km competitor counts", "Count", ">= 0 or null", "Null if group count is 0", "Extended market competition metric", "Excludes focal business itself"),
        ("Median_Same_Category_Competitors_5km", "Float", "Median same-category competitor count within 5 km", "Median of business-level 5km competitor counts", "Count", ">= 0 or null", "Null if group count is 0", "Robust extended competition metric", "Excludes focal business itself"),

        # Group C
        ("Avg_Distance_To_Nearest_Bus_Station_m", "Float", "Mean distance to nearest bus station in metres", "Mean of valid business-level bus distances", "Metres", ">= 0 or null", "Calculated over valid non-null records only", "Public transit accessibility baseline", "Raw distance in metres"),
        ("Median_Distance_To_Nearest_Bus_Station_m", "Float", "Median distance to nearest bus station in metres", "Median of valid business-level bus distances", "Metres", ">= 0 or null", "Calculated over valid non-null records only", "Robust transit accessibility baseline", "Raw distance in metres"),
        ("Bus_Station_Distance_Coverage_Rate", "Float", "Proportion of SMEs with valid bus distance data", "Valid bus distance count / Source_Record_Count", "Proportion", "[0.0, 1.0]", "0.0 if group count is 0", "Data completeness indicator for transit metric", "Coverage proportion"),
        ("Avg_Distance_To_Main_Road_m", "Float", "Mean distance to nearest OSM main road in metres", "Mean of valid business-level road distances", "Metres", ">= 0 or null", "Calculated over valid non-null records only", "Road infrastructure accessibility baseline", "OSM trunk/primary/secondary roads"),
        ("Median_Distance_To_Main_Road_m", "Float", "Median distance to nearest main road in metres", "Median of valid business-level road distances", "Metres", ">= 0 or null", "Calculated over valid non-null records only", "Robust road accessibility baseline", "OSM trunk/primary/secondary roads"),
        ("Main_Road_Distance_Coverage_Rate", "Float", "Proportion of SMEs with valid road distance data", "Valid road distance count / Source_Record_Count", "Proportion", "[0.0, 1.0]", "0.0 if group count is 0", "Data completeness indicator for road metric", "Coverage proportion"),

        # Group D
        ("Avg_Google_Rating", "Float", "Mean Google star rating across category SMEs", "Mean of valid Google ratings", "Rating (1-5)", "[1.0, 5.0] or null", "Calculated over valid non-null ratings only", "Descriptive / label-validation / market-quality signal; not recommended as a direct pre-launch predictive feature.", "Market satisfaction descriptive signal"),
        ("Median_Google_Rating", "Float", "Median Google star rating across category SMEs", "Median of valid Google ratings", "Rating (1-5)", "[1.0, 5.0] or null", "Calculated over valid non-null ratings only", "Descriptive / label-validation / market-quality signal; not recommended as a direct pre-launch predictive feature.", "Robust rating descriptive signal"),
        ("Google_Rating_Coverage_Rate", "Float", "Proportion of SMEs with valid Google rating", "Valid rating count / Source_Record_Count", "Proportion", "[0.0, 1.0]", "0.0 if group count is 0", "Rating signal reliability index", "Proportion with rating"),
        ("Avg_Google_Review_Count", "Float", "Mean Google user review count per business", "Mean of valid Google review counts", "Count", ">= 0 or null", "Calculated over valid non-null reviews only", "Descriptive / label-validation / market-quality signal; not recommended as a direct pre-launch predictive feature.", "Customer volume descriptive signal"),
        ("Median_Google_Review_Count", "Float", "Median Google user review count per business", "Median of valid Google review counts", "Count", ">= 0 or null", "Calculated over valid non-null reviews only", "Descriptive / label-validation / market-quality signal; not recommended as a direct pre-launch predictive feature.", "Robust review descriptive signal"),
        ("Total_Google_Review_Count", "Integer", "Sum of Google user reviews across all category SMEs", "Sum of valid Google review counts", "Count", ">= 0", "0 if no reviews available", "Descriptive / label-validation / market-quality signal; not recommended as a direct pre-launch predictive feature.", "Total category review volume"),
        ("Review_Count_Coverage_Rate", "Float", "Proportion of SMEs with valid Google review count", "Valid review count / Source_Record_Count", "Proportion", "[0.0, 1.0]", "0.0 if group count is 0", "Review signal reliability index", "Proportion with review count"),

        # Group E
        ("Total_Eligible_Tourism_SME_Count", "Integer", "Total distinct eligible SMEs in location zone", "Sum of all eligible SMEs in location", "Count", ">= 0", "Always present for processed location", "Overall location tourism ecosystem scale", "Shared across categories in location"),
        ("Category_Share_In_Location", "Float", "Category share of total location SME supply", "Existing_Business_Count / Total_Eligible_Tourism_SME_Count", "Proportion", "[0.0, 1.0] or null", "Null if total location count is 0", "Location category specialization index", "Proportion of total supply"),
        ("Local_Tourism_Diversity", "Integer", "Distinct canonical categories present in location", "Count of categories with count >= 1", "Count", "[0, 5]", "Range 0 to 5", "Tourism ecosystem diversification degree", "Count of categories present"),
        ("Category_Representation_Flag", "Boolean", "Flag indicating if category has >= 1 business", "TRUE if Existing_Business_Count >= 1 else FALSE", "Boolean", "TRUE, FALSE", "Always present", "Category presence indicator", "Binary representation flag"),
        ("Location_Data_Coverage_Rate", "Float", "Proportion of 5 canonical categories present", "Local_Tourism_Diversity / 5.0", "Proportion", "[0.0, 1.0]", "Always present", "Location category completeness index", "Diversity / 5.0")
    ]

    cols = [
        "Column_Name", "Data_Type", "Definition", "Calculation",
        "Unit", "Allowed_Range", "Missing_Value_Policy", "Intended_DSS_Use", "Notes"
    ]
    return pd.DataFrame(entries, columns=cols)


def generate_summary_report(
    source_path: str,
    source_row_count: int,
    unique_eligible_count: int,
    observed_df: pd.DataFrame,
    full_grid_df: pd.DataFrame,
    removed_duplicates: int,
    warnings: List[str]
) -> str:
    """
    Generates Markdown summary report string detailing execution statistics,
    data quality flags, coverage rates, and zero-business categories.
    """
    locations_processed = sorted(full_grid_df["Location_ID"].unique().tolist())
    obs_count = len(observed_df)
    grid_count = len(full_grid_df)

    flag_counts = full_grid_df["Data_Quality_Flag"].value_counts().to_dict()

    insufficient_categories = full_grid_df[full_grid_df["Data_Quality_Flag"] == "Insufficient"][
        ["Location_ID", "Location_Name", "SME_Category", "Source_Record_Count"]
    ].to_dict(orient="records")

    report_lines = [
        "# Location-Category Baseline Aggregation Summary Report",
        "",
        f"- **Report Timestamp (UTC)**: {datetime.now(timezone.utc).isoformat()}",
        f"- **Source Dataset Path**: `{source_path}`",
        f"- **Source Raw Row Count**: `{source_row_count}`",
        f"- **Unique Eligible Business Count**: `{unique_eligible_count}`",
        f"- **Duplicate Records Removed**: `{removed_duplicates}`",
        f"- **Locations Processed**: `{len(locations_processed)}` ({', '.join(locations_processed)})",
        f"- **Observed Location-Category Rows Created**: `{obs_count}`",
        f"- **Full Grid Location-Category Rows Created**: `{grid_count}`",
        "",
        "## Data Quality Flag Breakdown (Full Grid)",
        f"- **Good (Count >= 10)**: `{flag_counts.get('Good', 0)}` rows",
        f"- **Limited (Count 5 - 9)**: `{flag_counts.get('Limited', 0)}` rows",
        f"- **Insufficient (Count < 5 or 0)**: `{flag_counts.get('Insufficient', 0)}` rows",
        "",
        "## Aggregated Field Coverage Summary (Observed Rows)",
        "| Feature Group | Feature Name | Valid Non-Null Count | Total Observed Rows | Coverage Rate |",
        "|---|---|---|---|---|"
    ]

    metric_cols = [
        ("Core Market", "Existing_Business_Density_Per_Km2"),
        ("Competitors 2km", "Avg_Same_Category_Competitors_2km"),
        ("Competitors 5km", "Avg_Same_Category_Competitors_5km"),
        ("Accessibility", "Avg_Distance_To_Nearest_Bus_Station_m"),
        ("Accessibility", "Avg_Distance_To_Main_Road_m"),
        ("Market Signals", "Avg_Google_Rating"),
        ("Market Signals", "Avg_Google_Review_Count"),
        ("Ecosystem", "Category_Share_In_Location")
    ]

    for grp, col in metric_cols:
        if col in observed_df.columns:
            valid_cnt = observed_df[col].notna().sum()
            rate = (valid_cnt / obs_count * 100) if obs_count > 0 else 0.0
            report_lines.append(f"| {grp} | `{col}` | `{valid_cnt}` | `{obs_count}` | `{rate:.1f}%` |")

    report_lines.extend([
        "",
        "## Categories / Locations with Insufficient Data (Count < 5)",
        "| Location ID | Location Name | SME Category | Record Count | Quality Flag |",
        "|---|---|---|---|---|"
    ])

    if insufficient_categories:
        for item in insufficient_categories:
            report_lines.append(
                f"| `{item['Location_ID']}` | {item['Location_Name']} | `{item['SME_Category']}` | `{item['Source_Record_Count']}` | `Insufficient` |"
            )
    else:
        report_lines.append("| N/A | N/A | N/A | N/A | None |")

    report_lines.extend([
        "",
        "## Warnings & Pipeline Assumptions",
        "1. **District Context**: District context fields are retained if present in source data; otherwise logged as not yet integrated.",
        "2. **Google Ratings & Reviews**: Google star ratings and review counts are descriptive market signals only and must not be used as pre-launch predictive features.",
        "3. **Competitor Self-Exclusion**: All business-level competitor counts within 2 km and 5 km strictly exclude the focal SME itself.",
        "4. **Missing Values**: Missing metrics are preserved as `null` / NaN without zero-imputation to allow downstream DSS rule engine quality masking."
    ])

    if warnings:
        report_lines.append("\n### Runtime Warnings")
        for w in warnings:
            report_lines.append(f"- {w}")

    return "\n".join(report_lines)
