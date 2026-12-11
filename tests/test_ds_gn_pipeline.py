import shutil
from pathlib import Path
import pytest
import pandas as pd
import geopandas as gpd
import shapely.geometry as sg
from unittest.mock import MagicMock

from src import main as pipeline_cli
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


@pytest.fixture(autouse=True)
def isolate_test_workspace(tmp_path, monkeypatch):
    """Run pipeline unit tests in an isolated temp directory so real output/ is never overwritten."""
    repo_root = Path(__file__).resolve().parent.parent
    if (repo_root / "config").exists():
        shutil.copytree(repo_root / "config", tmp_path / "config")
    monkeypatch.chdir(tmp_path)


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


@pytest.mark.parametrize("outcome", ["published", "unpublished", "overpass_failed"])
def test_integrated_collection(sample_polygons, monkeypatch, outcome):
    gn_gdf, ds_gdf = sample_polygons
    monkeypatch.setenv("GOOGLE_MAPS_API_KEY", "fixture-key")
    monkeypatch.setattr(pipeline_cli, "load_and_prepare_ds_gn_boundaries", lambda *args, **kwargs: (gn_gdf, ds_gdf, []))
    inputs = Path("input")
    inputs.mkdir()
    shutil.copy2(Path(__file__).resolve().parents[1] / "input" / "category_queries.csv", inputs)
    places_client = MagicMock()
    places_client.search_nearby.return_value = {"places": []}
    monkeypatch.setattr(pipeline_cli, "GooglePlacesClient", lambda **kwargs: places_client)
    overpass_client = MagicMock()
    def query_overpass(cache_key, *args, **kwargs):
        if outcome == "overpass_failed" and cache_key.startswith("ds_poi_attractions_"):
            raise RuntimeError("Overpass collection failed")
        return {"elements": []}

    overpass_client.query_overpass.side_effect = query_overpass
    monkeypatch.setattr(pipeline_cli, "OverpassClient", lambda **kwargs: overpass_client)
    exporter = MagicMock()
    exporter.sync_from_output_dir.return_value = {"dss_published_batches": outcome == "published"}
    monkeypatch.setattr(pipeline_cli, "SupabasePostGISExporter", lambda **kwargs: exporter)

    options = {"destination_type": "Coastal", "resume": False, "db_export": True, "strict": True}
    if outcome == "overpass_failed":
        with pytest.raises(RuntimeError, match="Overpass collection failed"):
            pipeline_cli.execute_pipeline("DS01", **options)
        places_client.search_nearby.assert_not_called()
        exporter.sync_from_output_dir.assert_not_called()
        return
    if outcome == "published":
        pipeline_run_id = pipeline_cli.execute_pipeline("DS01", **options)
        master = pd.read_csv("output/gn_division_master_dataset.csv")
        assert list(master["pipeline_run_id"].unique()) == [pipeline_run_id]
    else:
        with pytest.raises(RuntimeError, match="not published"):
            pipeline_cli.execute_pipeline("DS01", **options)
    assert exporter.sync_from_output_dir.call_args.kwargs["prepare_schema"] is False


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


def test_poi_query_grouped_and_way_area_extracted(sample_polygons):
    import json

    gn_gdf, ds_gdf = sample_polygons
    mock_overpass = MagicMock()
    mock_overpass.timeout_seconds = 60
    # Polygon spanning both GN001 (80.0-80.1) and GN002 (80.1-80.2)
    mock_overpass.query_overpass.return_value = {
        "elements": [
            {
                "type": "way",
                "id": 42,
                "tags": {"natural": "beach", "name": "Long Beach"},
                "center": {"lat": 6.05, "lon": 80.1},
                "geometry": [
                    {"lat": 6.04, "lon": 80.08},
                    {"lat": 6.04, "lon": 80.12},
                    {"lat": 6.06, "lon": 80.12},
                    {"lat": 6.06, "lon": 80.08},
                    {"lat": 6.04, "lon": 80.08},
                ],
            }
        ]
    }

    harvester = DSPOIHarvester(overpass_client=mock_overpass, cache_manager=MagicMock(), logger=logger)
    q = harvester.build_ds_overpass_query(6.05, 80.1, 15000.0)
    assert "out geom qt;" in q
    assert 'nwr["natural"~"' in q

    poi_df = harvester.harvest_ds_pois(ds_gdf, gn_gdf)
    assert len(poi_df) == 1
    assert poi_df["POI_Area_km2"].iloc[0] is not None
    assert poi_df["POI_Area_km2"].iloc[0] > 0
    intersecting = json.loads(poi_df["Intersecting_GN_Divisions_JSON"].iloc[0])
    assert set(intersecting) == {"GN001", "GN002"}


def test_accessibility_transport_access_counts_and_null_distance(sample_polygons):
    gn_gdf, ds_gdf = sample_polygons
    mock_overpass = MagicMock()
    gn1_lat = gn_gdf.iloc[0]["GN_PointOnSurface_Lat"]
    gn1_lon = gn_gdf.iloc[0]["GN_PointOnSurface_Lon"]
    mock_overpass.query_overpass.return_value = {
        "elements": [
            {"type": "node", "id": 1, "lat": gn1_lat + 0.005, "lon": gn1_lon, "tags": {"amenity": "bus_station"}},
            {"type": "node", "id": 2, "lat": gn1_lat + 0.002, "lon": gn1_lon, "tags": {"highway": "bus_stop"}},
            {"type": "node", "id": 3, "lat": gn1_lat + 0.030, "lon": gn1_lon, "tags": {"railway": "station"}},
        ]
    }

    analyzer = GNAccessibilityAnalyzer(overpass_client=mock_overpass, cache_manager=MagicMock(), logger=logger)
    access_df = analyzer.process_gn_accessibility(gn_gdf, ds_gdf)

    gn1 = access_df[access_df["GN_Division_ID"] == "GN001"].iloc[0]
    assert gn1["Count_Transport_Access_within_2km"] == 2
    assert gn1["Count_Transport_Access_within_5km"] == 3
    assert gn1["Distance_to_Nearest_Transport_Access_m"] < 500.0

    # Verify missing Transport_Access distance stays NULL instead of 0.0 in GNMasterPipeline
    biz_summary = pd.DataFrame([
        {"GN_Division_ID": "GN001", "DS_Division_ID": "DS01", "GN_Area_km2": 1.0},
        {"GN_Division_ID": "GN002", "DS_Division_ID": "DS01", "GN_Area_km2": 1.0},
    ])
    empty_access = pd.DataFrame([
        {"GN_Division_ID": "GN001", "DS_Division_ID": "DS01", "Distance_to_Nearest_Bus_Station_m": None, "Distance_to_Nearest_Railway_Station_m": None, "Distance_to_Nearest_Main_Road_m": None},
        {"GN_Division_ID": "GN002", "DS_Division_ID": "DS01", "Distance_to_Nearest_Bus_Station_m": None, "Distance_to_Nearest_Railway_Station_m": None, "Distance_to_Nearest_Main_Road_m": None},
    ])
    poi_summary = pd.DataFrame([
        {"GN_Division_ID": "GN001", "DS_Division_ID": "DS01"},
        {"GN_Division_ID": "GN002", "DS_Division_ID": "DS01"},
    ])
    master_df = GNMasterPipeline(logger=logger).build_gn_master_dataset(
        gn_gdf, biz_summary, empty_access, poi_summary
    )
    assert pd.isna(master_df["distance_to_nearest_Transport_Access_m"]).all()


def test_business_collector_respects_resume_false(sample_polygons):
    gn_gdf, _ = sample_polygons
    gn_sub = gn_gdf.iloc[[0]].copy()
    mock_cache = MagicMock()
    mock_cache.has_google_places_cache.return_value = True
    mock_places = MagicMock()
    mock_places.search_nearby.return_value = {"places": []}

    collector = GNBusinessCollector(places_client=mock_places, cache_manager=mock_cache, logger=logger)
    collector.collect_and_assign_businesses(
        gn_sub,
        category_queries=[{"SME_Category": "Accommodation", "Google_Included_Type": "lodging"}],
        resume=False,
    )
    mock_cache.load_google_places_cache.assert_not_called()
    mock_places.search_nearby.assert_called_once()
