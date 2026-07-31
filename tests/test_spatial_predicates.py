import pytest
import geopandas as gpd
import shapely.geometry as sg
from src.validator import DataValidator
from src.competitor_calculator import CompetitorCalculator


def create_test_location_boundaries():
    # Polygon 1: Hikkaduwa (80.0 to 80.1, 6.0 to 6.1)
    p1 = sg.Polygon([(80.0, 6.0), (80.1, 6.0), (80.1, 6.1), (80.0, 6.1)])
    # Polygon 2: Unawatuna (80.2 to 80.3, 6.0 to 6.1)
    p2 = sg.Polygon([(80.2, 6.0), (80.3, 6.0), (80.3, 6.1), (80.2, 6.1)])
    # Polygon 3: Overlapping with P1 for multi-location conflict test (80.05 to 80.15, 6.05 to 6.15)
    p3 = sg.Polygon([(80.05, 6.05), (80.15, 6.05), (80.15, 6.15), (80.05, 6.15)])

    data = [
        {"Town_ID": "T001", "Tourism_Location_Label": "Hikkaduwa", "GN_PCODEs": "LK4001", "Boundary_Type": "Single", "Boundary_Source": "Source", "geometry": p1},
        {"Town_ID": "T002", "Tourism_Location_Label": "Unawatuna", "GN_PCODEs": "LK4002", "Boundary_Type": "Single", "Boundary_Source": "Source", "geometry": p2},
        {"Town_ID": "T003", "Tourism_Location_Label": "OverlapZone", "GN_PCODEs": "LK4003", "Boundary_Type": "Single", "Boundary_Source": "Source", "geometry": p3},
    ]
    return gpd.GeoDataFrame(data, crs="EPSG:4326")


def test_spatial_predicate_classification():
    loc_gdf = create_test_location_boundaries()
    loc_gdf_no_overlap = loc_gdf[loc_gdf["Town_ID"].isin(["T001", "T002"])]

    candidates = [
        {"Google_Place_ID": "P1_Inside", "Business_Name": "Hotel inside Hikkaduwa", "Latitude": 6.05, "Longitude": 80.05, "SME_Category": "Accommodation"},
        {"Google_Place_ID": "P2_Outside", "Business_Name": "Hotel outside all boundaries", "Latitude": 6.50, "Longitude": 80.50, "SME_Category": "Accommodation"},
        {"Google_Place_ID": "P3_Edge", "Business_Name": "Hotel on boundary edge", "Latitude": 6.00, "Longitude": 80.05, "SME_Category": "Accommodation"},
    ]

    validator = DataValidator(category_mapping={})
    _, inside, outside, edge, invalid = validator.classify_candidates_spatially(candidates, loc_gdf_no_overlap)

    assert len(inside) == 1
    assert inside[0]["Google_Place_ID"] == "P1_Inside"
    assert inside[0]["Spatial_Classification"] == "Inside_Boundary"
    assert inside[0]["Within_Town_Boundary"] is True

    assert len(outside) == 1
    assert outside[0]["Google_Place_ID"] == "P2_Outside"
    assert outside[0]["Spatial_Classification"] == "Outside_Boundary"

    assert len(edge) == 1
    assert edge[0]["Google_Place_ID"] == "P3_Edge"
    assert edge[0]["Spatial_Classification"] == "Boundary_Edge_Review"


def test_multi_location_conflict_detection():
    loc_gdf = create_test_location_boundaries() # Includes T001 and T003 overlapping zone

    # Point at (6.07, 80.07) falls inside both T001 and T003
    candidates = [
        {"Google_Place_ID": "P_Conflict", "Business_Name": "Hotel in Overlap Zone", "Latitude": 6.07, "Longitude": 80.07, "SME_Category": "Accommodation"}
    ]

    validator = DataValidator(category_mapping={})
    _, inside, outside, edge, invalid = validator.classify_candidates_spatially(candidates, loc_gdf)

    assert len(inside) == 0
    assert len(edge) == 1
    assert edge[0]["Spatial_Classification"] == "Multiple_Selected_Locations_Error"


def test_category_priority_deduplication():
    candidates = [
        {"Google_Place_ID": "P100", "Business_Name": "Hotel & Restaurant", "SME_Category": "Food_Beverage"},
        {"Google_Place_ID": "P100", "Business_Name": "Hotel & Restaurant", "SME_Category": "Accommodation"}
    ]

    validator = DataValidator(
        category_mapping={},
        category_priority=["Accommodation", "Food_Beverage", "Wellness"]
    )

    canonical = validator.deduplicate_canonical_places(candidates)
    assert len(canonical) == 1
    # Accommodation has higher priority than Food_Beverage
    assert canonical[0]["SME_Category"] == "Accommodation"


def test_dual_dataset_cross_boundary_competitor_counting():
    # Focal business strictly inside boundary
    focal = [
        {"Google_Place_ID": "P_Focal", "SME_Category": "Accommodation", "Latitude": 6.05, "Longitude": 80.05}
    ]

    # Market context includes focal business + competitor outside boundary (500m away)
    market_context = [
        {"Google_Place_ID": "P_Focal", "SME_Category": "Accommodation", "Latitude": 6.05, "Longitude": 80.05},
        {"Google_Place_ID": "P_Outside_Comp", "SME_Category": "Accommodation", "Latitude": 6.054, "Longitude": 80.054}
    ]

    res = CompetitorCalculator.compute_dual_dataset_competitor_counts(focal, market_context)
    assert res[0]["Same_Type_Competitor_Count_2km"] == 1
    assert "cross-boundary inclusion allowed" in res[0]["Competitor_Context_Definition"]
