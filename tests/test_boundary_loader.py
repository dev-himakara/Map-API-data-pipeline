import pytest
import pandas as pd
import geopandas as gpd
import shapely.geometry as sg
from src.boundary_loader import (
    load_sampling_frame,
    validate_clusters_are_contiguous,
    build_location_boundaries,
    generate_search_points_and_radii
)


def create_synthetic_adm4_gdf():
    """Creates synthetic GeoDataFrame with 3 contiguous polygons and 1 separate polygon."""
    poly1 = sg.Polygon([(80.0, 6.0), (80.1, 6.0), (80.1, 6.1), (80.0, 6.1)])  # LK4001
    poly2 = sg.Polygon([(80.1, 6.0), (80.2, 6.0), (80.2, 6.1), (80.1, 6.1)])  # LK4002 (touches poly1)
    poly3 = sg.Polygon([(80.2, 6.0), (80.3, 6.0), (80.3, 6.1), (80.2, 6.1)])  # LK4003 (touches poly2)
    poly_sep = sg.Polygon([(81.0, 7.0), (81.1, 7.0), (81.1, 7.1), (81.0, 7.1)]) # LK4099 (far away)

    data = [
        {"gn_pcode": "LK4001", "gn_name": "GN One", "ds_pcode": "LK301", "ds_name": "DS One", "district_pcode": "LK201", "district_name": "Dist One", "geometry": poly1},
        {"gn_pcode": "LK4002", "gn_name": "GN Two", "ds_pcode": "LK301", "ds_name": "DS One", "district_pcode": "LK201", "district_name": "Dist One", "geometry": poly2},
        {"gn_pcode": "LK4003", "gn_name": "GN Three", "ds_pcode": "LK301", "ds_name": "DS One", "district_pcode": "LK201", "district_name": "Dist One", "geometry": poly3},
        {"gn_pcode": "LK4099", "gn_name": "GN Sep", "ds_pcode": "LK302", "ds_name": "DS Two", "district_pcode": "LK201", "district_name": "Dist One", "geometry": poly_sep},
    ]
    return gpd.GeoDataFrame(data, crs="EPSG:4326")


def test_sampling_frame_pcode_parsing(tmp_path):
    csv_file = tmp_path / "sampling.csv"
    csv_file.write_text(
        "Town_ID,Tourism_Location_Label,District,DS_Division,GN_PCODEs,Boundary_Type,Boundary_Source,Search_Buffer_m,Selected,Notes\n"
        "T001,Test,Galle,Hikkaduwa,LK4001; LK4002 ,Dissolved_GN_Cluster,Source,500,Yes,\n"
    )

    df = load_sampling_frame(csv_file)
    assert df.iloc[0]["gn_pcode_list"] == ["LK4001", "LK4002"]


def test_missing_gn_pcode_detection():
    adm4_gdf = create_synthetic_adm4_gdf()
    sampling_frame = pd.DataFrame([{
        "Town_ID": "T001", "Tourism_Location_Label": "MissingTest", "District": "Galle",
        "DS_Division": "Hikkaduwa", "GN_PCODEs": "LK4001;LK4MISSING", "Boundary_Type": "Cluster",
        "Boundary_Source": "Source", "Search_Buffer_m": 500, "Selected": "Yes", "gn_pcode_list": ["LK4001", "LK4MISSING"]
    }])

    config = {"boundary": {"working_crs": "EPSG:5234"}}
    
    class DummyLogger:
        def info(self, msg): pass
        def warning(self, msg): pass

    with pytest.raises(ValueError, match="missing from ADM4 boundary dataset"):
        build_location_boundaries(adm4_gdf, sampling_frame, config, DummyLogger())


def test_duplicate_gn_pcode_assignment():
    adm4_gdf = create_synthetic_adm4_gdf()
    sampling_frame = pd.DataFrame([
        {"Town_ID": "T001", "Tourism_Location_Label": "A", "District": "G", "DS_Division": "H", "GN_PCODEs": "LK4001", "Boundary_Type": "Single", "Boundary_Source": "S", "Search_Buffer_m": 500, "Selected": "Yes", "gn_pcode_list": ["LK4001"]},
        {"Town_ID": "T002", "Tourism_Location_Label": "B", "District": "G", "DS_Division": "H", "GN_PCODEs": "LK4001", "Boundary_Type": "Single", "Boundary_Source": "S", "Search_Buffer_m": 500, "Selected": "Yes", "gn_pcode_list": ["LK4001"]}
    ])

    config = {"boundary": {"working_crs": "EPSG:5234"}}

    class DummyLogger:
        def info(self, msg): pass
        def warning(self, msg): pass

    with pytest.raises(ValueError, match="Duplicate GN P-code assignments"):
        build_location_boundaries(adm4_gdf, sampling_frame, config, DummyLogger())


def test_dissolve_contiguous_cluster():
    adm4_gdf = create_synthetic_adm4_gdf()
    sampling_frame = pd.DataFrame([{
        "Town_ID": "T001", "Tourism_Location_Label": "Cluster", "District": "Galle",
        "DS_Division": "Hikkaduwa", "GN_PCODEs": "LK4001;LK4002;LK4003", "Boundary_Type": "Dissolved_GN_Cluster",
        "Boundary_Source": "Source", "Search_Buffer_m": 500, "Selected": "Yes", "gn_pcode_list": ["LK4001", "LK4002", "LK4003"]
    }])

    config = {"boundary": {"working_crs": "EPSG:5234"}}

    class DummyLogger:
        def info(self, msg): pass
        def warning(self, msg): pass

    loc_gdf, meta_df = build_location_boundaries(adm4_gdf, sampling_frame, config, DummyLogger())
    assert len(loc_gdf) == 1
    assert loc_gdf.iloc[0]["GN_Count"] == 3


def test_noncontiguous_cluster_detection():
    adm4_gdf = create_synthetic_adm4_gdf()
    sampling_frame = pd.DataFrame([{
        "Town_ID": "T001", "Tourism_Location_Label": "Separated", "District": "Galle",
        "DS_Division": "Hikkaduwa", "GN_PCODEs": "LK4001;LK4099", "Boundary_Type": "Dissolved_GN_Cluster",
        "Boundary_Source": "Source", "Search_Buffer_m": 500, "Selected": "Yes", "gn_pcode_list": ["LK4001", "LK4099"]
    }])

    config = {"boundary": {"working_crs": "EPSG:5234", "allow_noncontiguous_cluster": False}}

    class DummyLogger:
        def info(self, msg): pass
        def warning(self, msg): pass

    with pytest.raises(ValueError, match="NOT contiguous"):
        build_location_boundaries(adm4_gdf, sampling_frame, config, DummyLogger())


def test_representative_point_and_radius():
    adm4_gdf = create_synthetic_adm4_gdf()
    sampling_frame = pd.DataFrame([{
        "Town_ID": "T001", "Tourism_Location_Label": "Single", "District": "Galle",
        "DS_Division": "Hikkaduwa", "GN_PCODEs": "LK4001", "Boundary_Type": "Single_GN_Division",
        "Boundary_Source": "Source", "Search_Buffer_m": 500, "Selected": "Yes", "gn_pcode_list": ["LK4001"]
    }])

    config = {"boundary": {"working_crs": "EPSG:5234", "minimum_api_radius_m": 1000, "maximum_api_radius_m": 50000}}

    class DummyLogger:
        def info(self, msg): pass
        def warning(self, msg): pass

    loc_gdf, _ = build_location_boundaries(adm4_gdf, sampling_frame, config, DummyLogger())
    search_params = generate_search_points_and_radii(loc_gdf, sampling_frame, config, DummyLogger())

    assert len(search_params) == 1
    lat = search_params.iloc[0]["Search_Latitude"]
    lon = search_params.iloc[0]["Search_Longitude"]
    radius = search_params.iloc[0]["Final_API_Search_Radius_m"]

    # Representative point must lie within WGS84 polygon bounds
    point = sg.Point(lon, lat)
    assert loc_gdf.iloc[0]["geometry"].contains(point) or loc_gdf.iloc[0]["geometry"].touches(point)
    assert radius >= 1000
