import pytest
import pandas as pd
import geopandas as gpd
import shapely.geometry as sg
from unittest.mock import MagicMock

from src.ds_gn_boundary_manager import load_and_prepare_ds_gn_boundaries, compute_equal_area_km2, load_ds_selection_frame
from src.gn_business_collector import GNBusinessCollector
from src.gn_business_summarizer import GNBusinessSummarizer
from src.gn_accessibility_analyzer import GNAccessibilityAnalyzer
from src.ds_poi_harvester import DSPOIHarvester
from src.gn_poi_distance_calculator import GNPOIDistanceCalculator
from src.gn_master_pipeline import GNMasterPipeline
from src.ds_gn_validator import DSGNValidator
from src.utils import setup_logger

logger = setup_logger("test_ds_gn")


@pytest.fixture
def sample_polygons():
    # Simple adjacent rectangular polygons in Sri Lanka bounding box (lon ~ 80.0, lat ~ 6.0)
    poly1 = sg.Polygon([(80.0, 6.0), (80.1, 6.0), (80.1, 6.1), (80.0, 6.1)])
    poly2 = sg.Polygon([(80.1, 6.0), (80.2, 6.0), (80.2, 6.1), (80.1, 6.1)])

    gn_gdf = gpd.GeoDataFrame({
        "GN_Division_ID": ["GN001", "GN002"],
        "GN_Division_Name": ["GN One", "GN Two"],
        "DS_Division_ID": ["DS01", "DS01"],
        "DS_Division_Name": ["DS One", "DS One"],
        "District_Name": ["District A", "District A"],
        "geometry": [poly1, poly2]
    }, crs="EPSG:4326")

    # Representative Points
    gn_reps = gn_gdf.geometry.representative_point()
    gn_gdf["GN_PointOnSurface_Lon"] = gn_reps.x
    gn_gdf["GN_PointOnSurface_Lat"] = gn_reps.y

    ds_poly = poly1.union(poly2)
    ds_gdf = gpd.GeoDataFrame({
        "DS_Division_ID": ["DS01"],
        "DS_Division_Name": ["DS One"],
        "District_Name": ["District A"],
        "geometry": [ds_poly]
    }, crs="EPSG:4326")
    ds_rep = ds_gdf.geometry.representative_point()
    ds_gdf["DS_PointOnSurface_Lon"] = ds_rep.x
    ds_gdf["DS_PointOnSurface_Lat"] = ds_rep.y

    return gn_gdf, ds_gdf


def test_point_on_surface_containment(sample_polygons):
    gn_gdf, ds_gdf = sample_polygons
    for _, row in gn_gdf.iterrows():
        pt = sg.Point(row["GN_PointOnSurface_Lon"], row["GN_PointOnSurface_Lat"])
        assert row["geometry"].contains(pt)

    for _, row in ds_gdf.iterrows():
        pt = sg.Point(row["DS_PointOnSurface_Lon"], row["DS_PointOnSurface_Lat"])
        assert row["geometry"].contains(pt)


def test_equal_area_km2_calculation(sample_polygons):
    gn_gdf, _ = sample_polygons
    gn_metric = compute_equal_area_km2(gn_gdf.copy(), projected_crs="EPSG:5234")
    assert "Area_km2" in gn_metric.columns
    assert (gn_metric["Area_km2"] > 0).all()


def test_gn_business_summarizer(sample_polygons):
    gn_gdf, _ = sample_polygons
    biz_df = pd.DataFrame([
        {"Business_ID": "B1", "Business_Category": "Accommodation", "GN_Division_ID": "GN001", "DS_Division_ID": "DS01"},
        {"Business_ID": "B2", "Business_Category": "Food_Beverage", "GN_Division_ID": "GN001", "DS_Division_ID": "DS01"},
        {"Business_ID": "B3", "Business_Category": "Accommodation", "GN_Division_ID": "GN002", "DS_Division_ID": "DS01"},
    ])

    summarizer = GNBusinessSummarizer()
    summary = summarizer.summarize_gn_businesses(gn_gdf, biz_df)

    assert "GN_Area_km2" in summary.columns
    assert "Business_Count_Accommodation" in summary.columns
    assert "Business_Density_Accommodation" in summary.columns

    gn1_rec = summary[summary["GN_Division_ID"] == "GN001"].iloc[0]
    assert gn1_rec["Business_Count_Accommodation"] == 1
    assert gn1_rec["Business_Count_Food_Beverage"] == 1
    assert gn1_rec["Total_Business_Count"] == 2


def test_bus_stop_deduplication():
    analyzer = GNAccessibilityAnalyzer(overpass_client=MagicMock(), cache_manager=MagicMock(), logger=logger)
    stops = [
        {"lat": 6.001, "lon": 80.001, "name": "Main Stop North"},
        {"lat": 6.0011, "lon": 80.0011, "name": "Main Stop South"},  # ~15 meters away
        {"lat": 6.050, "lon": 80.050, "name": "Distant Stop"}
    ]

    deduped = analyzer.deduplicate_bus_stops(stops, distance_threshold_m=50.0)
    assert len(deduped) == 2


def test_taxonomy_filter_exclusion():
    harvester = DSPOIHarvester(overpass_client=MagicMock(), cache_manager=MagicMock(), logger=logger)

    res_coastal = harvester.classify_element({"natural": "beach"})
    assert res_coastal is not None
    assert res_coastal[0] == "Coastal_Asset"

    res_amenity = harvester.classify_element({"amenity": "restaurant"})
    assert res_amenity is None  # Excluded

    res_transport = harvester.classify_element({"amenity": "bus_station"})
    assert res_transport is None  # Excluded from Part E (handled in Part D)


def test_gn_poi_distance_calculator(sample_polygons):
    gn_gdf, _ = sample_polygons
    poi_df = pd.DataFrame([
        {
            "OSM_UID": "node_1",
            "POI_Group": "Coastal_Asset",
            "Geometry_Type": "node",
            "POI_PointOnSurface_Lat": 6.005,
            "POI_PointOnSurface_Lon": 80.005,
            "Primary_GN_Division_ID": "GN001",
            "DS_Division_ID": "DS01"
        }
    ])

    calc = GNPOIDistanceCalculator(logger=logger)
    dist_summary = calc.compute_gn_poi_distances(gn_gdf, poi_df)

    assert "Distance_to_Nearest_Coastal_Asset_m" in dist_summary.columns
    assert "Count_Coastal_Asset_within_2km" in dist_summary.columns
    assert "Count_Coastal_Asset_within_5km" in dist_summary.columns


def test_gn_master_pipeline_merger(sample_polygons):
    gn_gdf, _ = sample_polygons
    biz_summary = pd.DataFrame([
        {"GN_Division_ID": "GN001", "DS_Division_ID": "DS01", "GN_Area_km2": 1.5, "Business_Count_Accommodation": 3, "Business_Density_Accommodation": 2.0},
        {"GN_Division_ID": "GN002", "DS_Division_ID": "DS01", "GN_Area_km2": 2.0, "Business_Count_Accommodation": 1, "Business_Density_Accommodation": 0.5}
    ])
    access_summary = pd.DataFrame([
        {"GN_Division_ID": "GN001", "DS_Division_ID": "DS01", "Distance_to_Nearest_Bus_Station_m": 120.0, "Distance_to_Nearest_Railway_Station_m": 500.0, "Distance_to_Nearest_Main_Road_m": 10.0},
        {"GN_Division_ID": "GN002", "DS_Division_ID": "DS01", "Distance_to_Nearest_Bus_Station_m": 10.0, "Distance_to_Nearest_Railway_Station_m": None, "Distance_to_Nearest_Main_Road_m": 150.0}
    ])
    poi_summary = pd.DataFrame([
        {"GN_Division_ID": "GN001", "DS_Division_ID": "DS01", "Distance_to_Nearest_Coastal_Asset_m": 120.0, "Count_Coastal_Asset_within_2km": 1, "Count_Coastal_Asset_within_5km": 1},
        {"GN_Division_ID": "GN002", "DS_Division_ID": "DS01", "Distance_to_Nearest_Coastal_Asset_m": 850.0, "Count_Coastal_Asset_within_2km": 0, "Count_Coastal_Asset_within_5km": 1}
    ])

    pipeline = GNMasterPipeline(logger=logger)
    master_df = pipeline.build_gn_master_dataset(gn_gdf, biz_summary, access_summary, poi_summary)

    assert len(master_df) == 2
    assert "business_count_Accommodation" in master_df.columns
    assert "distance_to_bus_station_m" in master_df.columns
    assert "distance_to_nearest_Coastal_Asset_m" in master_df.columns
    assert "ds_population_density" not in master_df.columns
    assert "ds_poverty_headcount_index" not in master_df.columns


def test_ds_gn_validator(sample_polygons):
    gn_gdf, ds_gdf = sample_polygons
    poi_df = pd.DataFrame([
        {
            "OSM_UID": "node_1",
            "POI_Group": "Coastal_Asset",
            "Geometry_Type": "node",
            "POI_PointOnSurface_Lat": 6.05,
            "POI_PointOnSurface_Lon": 80.05
        }
    ])

    gn_master_df = pd.DataFrame([
        {
            "gn_id": "GN001",
            "ds_id": "DS01",
            "gn_area_km2": 10.5,
            "business_count_Accommodation": 5,
            "business_density_Accommodation": 0.5
        }
    ])

    validator = DSGNValidator(logger=logger)
    val_results = validator.validate_pipeline(gn_gdf, ds_gdf, poi_df, gn_master_df)

    passed_rules = {r["Rule_ID"]: r["Passed"] for r in val_results}
    assert passed_rules["H.1"] is True
    assert passed_rules["H.2"] is True
    assert passed_rules["H.4"] is True
    assert passed_rules["H.5"] is True
