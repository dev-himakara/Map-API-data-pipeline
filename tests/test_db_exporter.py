"""
Unit tests for src/db_exporter.py
"""

import json
import pytest
import pandas as pd
import geopandas as gpd
import shapely.geometry as sg
from sqlalchemy import inspect, text
from src.db_exporter import SupabasePostGISExporter
from src.db_schema import GN_MASTER_COLUMNS


def test_db_exporter_missing_url_raises(monkeypatch):
    monkeypatch.delenv("SUPABASE_DB_URL", raising=False)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    with pytest.raises(ValueError, match="Database URL not found"):
        SupabasePostGISExporter()


@pytest.mark.parametrize("scheme", ["postgres", "postgresql"])
def test_generic_postgres_urls_select_psycopg2(scheme):
    exporter = SupabasePostGISExporter(f"{scheme}://user:pass@localhost/database")

    assert exporter.engine.dialect.driver == "psycopg2"


def test_db_exporter_df_export(tmp_path):
    db_file = tmp_path / "test.db"
    db_url = f"sqlite:///{db_file}"
    exporter = SupabasePostGISExporter(db_url=db_url)

    df = pd.DataFrame({
        "GN_Division_ID": ["LK3239180", "LK3239185"],
        "Total_Business_Count": [12, 5]
    })

    success = exporter.export_df(df, "test_gn_master")
    assert success is True

    # Verify table content
    read_df = pd.read_sql_table("test_gn_master", exporter.engine)
    assert len(read_df) == 2
    assert "GN_Division_ID" in read_df.columns


def test_db_exporter_upsert_ds_accumulates_and_replaces_matching_ds(tmp_path):
    db_file = tmp_path / "test_upsert.db"
    exporter = SupabasePostGISExporter(db_url=f"sqlite:///{db_file}")

    # Run 1: LK3239
    df_run1 = pd.DataFrame({
        "ds_id": ["LK3239", "LK3239"],
        "gn_id": ["LK3239005", "LK3239010"],
        "business_count": [10, 4],
    })
    assert exporter.export_df(df_run1, "gn_division_master") is True

    # Run 2: LK3240 (should accumulate alongside LK3239)
    df_run2 = pd.DataFrame({
        "ds_id": ["LK3240"],
        "gn_id": ["LK3240001"],
        "business_count": [7],
    })
    assert exporter.export_df(df_run2, "gn_division_master") is True

    read_df = pd.read_sql_table("gn_division_master", exporter.engine)
    assert len(read_df) == 3
    assert set(read_df["ds_id"]) == {"LK3239", "LK3240"}

    # Run 3: Re-run LK3239 with updated count (should replace LK3239 only, keep LK3240)
    df_run3 = pd.DataFrame({
        "ds_id": ["LK3239"],
        "gn_id": ["LK3239005"],
        "business_count": [99],
    })
    assert exporter.export_df(df_run3, "gn_division_master") is True

    read_df = pd.read_sql_table("gn_division_master", exporter.engine)
    assert len(read_df) == 2
    lk3239 = read_df[read_df["ds_id"] == "LK3239"]
    lk3240 = read_df[read_df["ds_id"] == "LK3240"]
    assert len(lk3239) == 1
    assert lk3239["business_count"].iloc[0] == 99
    assert len(lk3240) == 1
    assert lk3240["business_count"].iloc[0] == 7


def test_db_exporter_upsert_ds_handles_mixed_case_ds_division_id(tmp_path):
    db_file = tmp_path / "test_mixed_case.db"
    exporter = SupabasePostGISExporter(db_url=f"sqlite:///{db_file}")

    df1 = pd.DataFrame({
        "DS_Division_ID": ["LK3239"],
        "Place_ID": ["p1"],
    })
    df2 = pd.DataFrame({
        "DS_Division_ID": ["LK3240"],
        "Place_ID": ["p2"],
    })
    df1_updated = pd.DataFrame({
        "DS_Division_ID": ["LK3239"],
        "Place_ID": ["p1_new"],
    })

    exporter.export_df(df1, "sme_business_records")
    exporter.export_df(df2, "sme_business_records")
    exporter.export_df(df1_updated, "sme_business_records")

    read_df = pd.read_sql_table("sme_business_records", exporter.engine)
    assert len(read_df) == 2
    assert set(read_df["Place_ID"]) == {"p1_new", "p2"}


def test_db_exporter_explicit_replace_overwrites_all(tmp_path):
    db_file = tmp_path / "test_replace.db"
    exporter = SupabasePostGISExporter(db_url=f"sqlite:///{db_file}")

    exporter.export_df(pd.DataFrame({"ds_id": ["LK3239"], "val": [1]}), "gn_division_master")
    exporter.export_df(
        pd.DataFrame({"ds_id": ["LK3240"], "val": [2]}),
        "gn_division_master",
        if_exists="replace",
    )

    read_df = pd.read_sql_table("gn_division_master", exporter.engine)
    assert len(read_df) == 1
    assert read_df["ds_id"].iloc[0] == "LK3240"


def test_db_exporter_sync_from_output_dir_accumulates(tmp_path):
    db_file = tmp_path / "test_sync.db"
    exporter = SupabasePostGISExporter(db_url=f"sqlite:///{db_file}")

    out1 = tmp_path / "out1"
    out1.mkdir()
    pd.DataFrame({"ds_id": ["LK3239"], "gn_id": ["G1"]}).to_csv(
        out1 / "gn_division_master_dataset.csv", index=False
    )
    exporter.sync_from_output_dir(output_dir=out1)

    out2 = tmp_path / "out2"
    out2.mkdir()
    pd.DataFrame({"ds_id": ["LK3240"], "gn_id": ["G2"]}).to_csv(
        out2 / "gn_division_master_dataset.csv", index=False
    )
    exporter.sync_from_output_dir(output_dir=out2)

    read_df = pd.read_sql_table("gn_division_master", exporter.engine)
    assert set(read_df["ds_id"]) == {"LK3239", "LK3240"}


def _make_sample_boundaries(ds_id: str, gn_ids: list):
    polys = [
        sg.Polygon([(80.0 + i * 0.01, 6.0), (80.01 + i * 0.01, 6.0), (80.01 + i * 0.01, 6.01), (80.0 + i * 0.01, 6.01)])
        for i in range(len(gn_ids))
    ]
    gn_gdf = gpd.GeoDataFrame(
        {
            "GN_Division_ID": gn_ids,
            "GN_Division_Name": [f"Name {g}" for g in gn_ids],
            "DS_Division_ID": [ds_id] * len(gn_ids),
            "DS_Division_Name": [f"DS {ds_id}"] * len(gn_ids),
            "District_Name": ["Matara"] * len(gn_ids),
            "GN_PointOnSurface_Lat": [6.005] * len(gn_ids),
            "GN_PointOnSurface_Lon": [80.005 + i * 0.01 for i in range(len(gn_ids))],
            "Boundary_Source": ["Official GeoJSON"] * len(gn_ids),
            "Boundary_Version_Date": ["2026-12-06"] * len(gn_ids),
            "geometry": polys,
        },
        crs="EPSG:4326",
    )
    ds_gdf = gpd.GeoDataFrame(
        {
            "DS_Division_ID": [ds_id],
            "DS_Division_Name": [f"DS {ds_id}"],
            "District_Name": ["Matara"],
            "Boundary_Source": ["Official GeoJSON"],
            "Boundary_Version_Date": ["2026-12-06"],
            "geometry": [gn_gdf.union_all()],
        },
        crs="EPSG:4326",
    )
    return gn_gdf, ds_gdf


def test_normalized_schema_full_sync_and_accumulation(tmp_path):
    db_file = tmp_path / "normalized.db"
    exporter = SupabasePostGISExporter(db_url=f"sqlite:///{db_file}")

    # Run 1: LK3239 (includes deprecated columns in CSV to verify stripping)
    out1 = tmp_path / "out_lk3239"
    out1.mkdir()
    gn1, ds1 = _make_sample_boundaries("LK3239", ["LK3239005", "LK3239010"])

    master1 = pd.DataFrame([
        {
            "pipeline_run_id": "RUN-1",
            "ds_id": "LK3239",
            "gn_id": "LK3239005",
            "gn_name": "Name LK3239005",
            "destination_type": "Coastal",
            "gn_area_km2": 1.2,
            "ds_population_density": 100.0,
            "ds_poverty_headcount_index": 5.0,
            "source_name": "Tourism SME Pipeline",
            "data_collection_date": "2026-12-06T10:00:00",
        },
        {
            "pipeline_run_id": "RUN-1",
            "ds_id": "LK3239",
            "gn_id": "LK3239010",
            "gn_name": "Name LK3239010",
            "destination_type": "Coastal",
            "gn_area_km2": 2.4,
            "ds_population_density": 100.0,
            "ds_poverty_headcount_index": 5.0,
            "source_name": "Tourism SME Pipeline",
            "data_collection_date": "2026-12-06T10:00:00",
        },
    ])
    master1.to_csv(out1 / "gn_division_master_dataset.csv", index=False)

    # Same business appearing in two categories should normalize cleanly
    biz1 = pd.DataFrame([
        {
            "Business_ID": "BIZ_1",
            "Business_Name": "Beach Cafe",
            "Business_Category": "Food_Beverage",
            "GPS_Latitude": 6.004,
            "GPS_Longitude": 80.004,
            "GN_Division_ID": "LK3239005",
            "DS_Division_ID": "LK3239",
            "Assignment_Method": "Within",
            "Google_Rating": 4.5,
            "Review_Count": 120,
            "Business_Status": "OPERATIONAL",
            "Data_Collection_At": "2026-12-06T10:00:00",
            "Data_Source": "Google Places API",
        },
        {
            "Business_ID": "BIZ_1",
            "Business_Name": "Beach Cafe",
            "Business_Category": "Accommodation",
            "GPS_Latitude": 6.004,
            "GPS_Longitude": 80.004,
            "GN_Division_ID": "LK3239005",
            "DS_Division_ID": "LK3239",
            "Assignment_Method": "Within",
            "Google_Rating": 4.5,
            "Review_Count": 120,
            "Business_Status": "OPERATIONAL",
            "Data_Collection_At": "2026-12-06T10:00:00",
            "Data_Source": "Google Places API",
        },
    ])
    biz1.to_csv(out1 / "business_records_gn.csv", index=False)

    poi1 = pd.DataFrame([
        {
            "OSM_Element_Type": "way",
            "OSM_Element_ID": 1001,
            "OSM_UID": "way_1001",
            "POI_Name": "Weligama Beach",
            "POI_Group": "Coastal_Asset",
            "POI_Subtype": "beach",
            "POI_PointOnSurface_Lat": 6.003,
            "POI_PointOnSurface_Lon": 80.006,
            "POI_Area_km2": 0.5,
            "Geometry_Type": "way",
            "Primary_GN_Division_ID": "LK3239005",
            "Intersecting_GN_Divisions_JSON": json.dumps(["LK3239005", "LK3239010"]),
            "DS_Division_ID": "LK3239",
            "Raw_OSM_Tags_JSON": json.dumps({"natural": "beach"}),
            "OSM_Extraction_At": "2026-12-06T10:00:00",
            "OSM_Data_License": "ODbL 1.0",
            "Attribution_Text": "OSM Attribution",
        }
    ])
    poi1.to_csv(out1 / "ds_poi_attraction_master.csv", index=False)

    res1 = exporter.sync_from_output_dir(output_dir=out1, gn_gdf=gn1, ds_gdf=ds1)
    assert res1["admin_ds_divisions"] is True
    assert res1["admin_gn_boundaries"] is True
    assert res1["gn_division_master"] is True
    assert res1["sme_businesses"] is True
    assert res1["sme_business_categories"] is True
    assert res1["ds_poi_attractions"] is True
    assert res1["poi_gn_intersections"] is True

    # Run 2: LK3240 (including a shared cross-border POI way_1001 to verify no PK conflict)
    out2 = tmp_path / "out_lk3240"
    out2.mkdir()
    gn2, ds2 = _make_sample_boundaries("LK3240", ["LK3240001"])
    pd.DataFrame([
        {
            "pipeline_run_id": "RUN-2",
            "ds_id": "LK3240",
            "gn_id": "LK3240001",
            "gn_name": "Name LK3240001",
            "destination_type": "Cultural",
            "gn_area_km2": 3.0,
            "source_name": "Tourism SME Pipeline",
            "data_collection_date": "2026-12-06T10:05:00",
        }
    ]).to_csv(out2 / "gn_division_master_dataset.csv", index=False)
    pd.DataFrame([
        {
            "OSM_Element_Type": "way",
            "OSM_Element_ID": 1001,
            "OSM_UID": "way_1001",
            "POI_Name": "Weligama Beach",
            "POI_Group": "Coastal_Asset",
            "POI_Subtype": "beach",
            "POI_PointOnSurface_Lat": 6.003,
            "POI_PointOnSurface_Lon": 80.006,
            "POI_Area_km2": 0.5,
            "Geometry_Type": "way",
            "Primary_GN_Division_ID": "LK3240001",
            "Intersecting_GN_Divisions_JSON": json.dumps(["LK3240001"]),
            "DS_Division_ID": "LK3240",
            "Raw_OSM_Tags_JSON": json.dumps({"natural": "beach"}),
            "OSM_Extraction_At": "2026-12-06T10:05:00",
            "OSM_Data_License": "ODbL 1.0",
            "Attribution_Text": "OSM Attribution",
        }
    ]).to_csv(out2 / "ds_poi_attraction_master.csv", index=False)

    exporter.sync_from_output_dir(output_dir=out2, gn_gdf=gn2, ds_gdf=ds2)

    # Verify normalized tables and preserved gn_division_master structure
    ds_tbl = pd.read_sql_table("admin_ds_divisions", exporter.engine)
    assert set(ds_tbl["ds_id"]) == {"LK3239", "LK3240"}
    assert dict(zip(ds_tbl["ds_id"], ds_tbl["destination_type"])) == {"LK3239": "Coastal", "LK3240": "Cultural"}

    master_tbl = pd.read_sql_table("gn_division_master", exporter.engine)
    assert list(master_tbl.columns) == GN_MASTER_COLUMNS
    assert "ds_population_density" not in master_tbl.columns
    assert "ds_poverty_headcount_index" not in master_tbl.columns
    assert set(master_tbl["ds_id"]) == {"LK3239", "LK3240"}

    biz_tbl = pd.read_sql_table("sme_businesses", exporter.engine)
    cat_tbl = pd.read_sql_table("sme_business_categories", exporter.engine)
    assert len(biz_tbl) == 1
    assert biz_tbl["pipeline_run_id"].iloc[0] == "RUN-1"
    assert len(cat_tbl) == 2

    poi_tbl = pd.read_sql_table("ds_poi_attractions", exporter.engine)
    assert poi_tbl["pipeline_run_id"].iloc[0] == "RUN-2"

    runs_tbl = pd.read_sql_table("pipeline_runs", exporter.engine)
    assert set(runs_tbl["pipeline_run_id"]) == {"RUN-1", "RUN-2"}
    assert "LK3239" in runs_tbl[runs_tbl["pipeline_run_id"] == "RUN-1"]["ds_ids"].iloc[0]

    with exporter.engine.connect() as conn:
        view_rows = conn.execute(text("SELECT business_id, business_category FROM v_sme_business_records")).fetchall()
        assert len(view_rows) == 2

    inter_tbl = pd.read_sql_table("poi_gn_intersections", exporter.engine)
    assert set(inter_tbl["gn_id"]) == {"LK3239005", "LK3239010", "LK3240001"}


def test_legacy_schema_detection_and_reset(tmp_path):
    db_file = tmp_path / "legacy.db"
    exporter = SupabasePostGISExporter(db_url=f"sqlite:///{db_file}")

    # Simulate legacy flat table exported by old pandas.to_sql
    pd.DataFrame({"DS_Division_ID": ["LK3239"], "GN_Division_ID": ["G1"]}).to_sql(
        "admin_gn_boundaries", exporter.engine, if_exists="replace", index=False
    )

    out = tmp_path / "out"
    out.mkdir()
    pd.DataFrame({"ds_id": ["LK3239"], "gn_id": ["G1"]}).to_csv(
        out / "gn_division_master_dataset.csv", index=False
    )

    with pytest.raises(RuntimeError, match="Legacy unnormalized schema"):
        exporter.sync_from_output_dir(output_dir=out)

    # Resetting schema migrates cleanly to normalized tables
    exporter.sync_from_output_dir(output_dir=out, reset_schema=True)
    inspector = inspect(exporter.engine)
    assert "admin_ds_divisions" in inspector.get_table_names()
    assert "sme_businesses" in inspector.get_table_names()
    assert "poi_gn_intersections" in inspector.get_table_names()


def test_sync_skips_empty_zero_byte_csv(tmp_path):
    db_file = tmp_path / "empty_csv.db"
    exporter = SupabasePostGISExporter(db_url=f"sqlite:///{db_file}")

    out = tmp_path / "out"
    out.mkdir()
    pd.DataFrame({"ds_id": ["LK3239"], "gn_id": ["G1"]}).to_csv(
        out / "gn_division_master_dataset.csv", index=False
    )
    # 0-byte empty CSVs (e.g. when no businesses/POIs were harvested)
    (out / "business_records_gn.csv").write_text("")
    (out / "ds_poi_attraction_master.csv").write_text("")

    res = exporter.sync_from_output_dir(output_dir=out)
    assert res["gn_division_master"] is True
    assert "sme_businesses" not in res
    assert "ds_poi_attractions" not in res


def test_multi_row_batch_upsert_across_chunks(tmp_path):
    db_file = tmp_path / "batch_upsert.db"
    exporter = SupabasePostGISExporter(db_url=f"sqlite:///{db_file}")

    out = tmp_path / "out_batch"
    out.mkdir()
    # 150 businesses forces multiple multi-row INSERT chunks on SQLite (900 // 12 = 75 rows/chunk)
    biz_rows = [
        {
            "Business_ID": f"BIZ_{i}",
            "Business_Name": f"Place {i}",
            "Business_Category": "Accommodation",
            "GPS_Latitude": 6.0 + i * 0.0001,
            "GPS_Longitude": 80.0 + i * 0.0001,
            "GN_Division_ID": "LK3239005",
            "DS_Division_ID": "LK3239",
            "Assignment_Method": "Within",
            "Google_Rating": 4.2,
            "Review_Count": i,
            "Business_Status": "OPERATIONAL",
            "Data_Collection_At": "2026-12-06T12:00:00",
            "Data_Source": "Google Places API",
        }
        for i in range(150)
    ]
    pd.DataFrame(biz_rows).to_csv(out / "business_records_gn.csv", index=False)

    res = exporter.sync_from_output_dir(output_dir=out)
    assert res["sme_businesses"] is True
    biz_tbl = pd.read_sql_table("sme_businesses", exporter.engine)
    assert len(biz_tbl) == 150


def test_detect_output_ds_ids(tmp_path):
    from src.main import _detect_output_ds_ids

    out = tmp_path / "out_detect"
    out.mkdir()
    pd.DataFrame({"ds_id": ["lk3239", "LK3240"]}).to_csv(
        out / "gn_division_master_dataset.csv", index=False
    )
    (out / "ds_poi_attraction_master.csv").write_text("")

    assert _detect_output_ds_ids(out) == {"LK3239", "LK3240"}


def test_dss_batch_publication_marker_and_rollback(tmp_path, monkeypatch):
    db_file = tmp_path / "publish_contract.db"
    exporter = SupabasePostGISExporter(db_url=f"sqlite:///{db_file}")

    # Publish valid batch RUN-1 for LK3239 (2 GNs, 1 business with 2 categories, 1 POI with 2 intersections)
    out1 = tmp_path / "out_v1"
    out1.mkdir()
    gn1, ds1 = _make_sample_boundaries("LK3239", ["LK3239005", "LK3239010"])
    pd.DataFrame([
        {"pipeline_run_id": "RUN-1", "ds_id": "LK3239", "gn_id": "LK3239005", "gn_name": "GN5"},
        {"pipeline_run_id": "RUN-1", "ds_id": "LK3239", "gn_id": "LK3239010", "gn_name": "GN10"},
    ]).to_csv(out1 / "gn_division_master_dataset.csv", index=False)
    pd.DataFrame([
        {"Business_ID": "B1", "Business_Name": "Hotel A", "Business_Category": "Accommodation", "GPS_Latitude": 6.004, "GPS_Longitude": 80.004, "GN_Division_ID": "LK3239005", "DS_Division_ID": "LK3239"},
        {"Business_ID": "B1", "Business_Name": "Hotel A", "Business_Category": "Food_Beverage", "GPS_Latitude": 6.004, "GPS_Longitude": 80.004, "GN_Division_ID": "LK3239005", "DS_Division_ID": "LK3239"},
    ]).to_csv(out1 / "business_records_gn.csv", index=False)
    pd.DataFrame([
        {
            "OSM_Element_Type": "node", "OSM_Element_ID": 10, "OSM_UID": "node_10",
            "POI_Name": "Beach", "POI_Group": "Coastal_Asset", "POI_Subtype": "Beach",
            "POI_PointOnSurface_Lat": 6.005, "POI_PointOnSurface_Lon": 80.005,
            "Geometry_Type": "node", "Primary_GN_Division_ID": "LK3239005",
            "Intersecting_GN_Divisions_JSON": json.dumps(["LK3239005", "LK3239010"]),
            "DS_Division_ID": "LK3239", "Raw_OSM_Tags_JSON": "{}", "OSM_Data_License": "ODbL 1.0",
            "Attribution_Text": "OSM",
        }
    ]).to_csv(out1 / "ds_poi_attraction_master.csv", index=False)

    res1 = exporter.sync_from_output_dir(output_dir=out1, gn_gdf=gn1, ds_gdf=ds1)
    assert res1["dss_published_batches"] is True

    batches = pd.read_sql_table("dss_published_batches", exporter.engine)
    assert len(batches) == 1
    row = batches.iloc[0]
    assert row["ds_id"] == "LK3239"
    assert row["pipeline_run_id"] == "RUN-1"
    assert row["gn_rows"] == 2
    assert row["business_rows"] == 1
    assert row["category_rows"] == 2
    assert row["poi_rows"] == 1
    assert row["intersection_rows"] == 2

    # Case A: Incomplete GN coverage (missing LK3239010) must roll back and keep RUN-1
    out_bad_gn = tmp_path / "out_bad_gn"
    out_bad_gn.mkdir()
    pd.DataFrame([
        {"pipeline_run_id": "RUN-BAD-GN", "ds_id": "LK3239", "gn_id": "LK3239005", "gn_name": "GN5"},
    ]).to_csv(out_bad_gn / "gn_division_master_dataset.csv", index=False)
    with pytest.raises(ValueError, match="missing 1 expected GN"):
        exporter.sync_from_output_dir(output_dir=out_bad_gn, gn_gdf=gn1, ds_gdf=ds1)

    # Case B: Failure during publish_dss_batch after writes must roll back RUN-2 writes and keep RUN-1
    out2 = tmp_path / "out_v2"
    out2.mkdir()
    pd.DataFrame([
        {"pipeline_run_id": "RUN-2", "ds_id": "LK3239", "gn_id": "LK3239005", "gn_name": "GN5_NEW"},
        {"pipeline_run_id": "RUN-2", "ds_id": "LK3239", "gn_id": "LK3239010", "gn_name": "GN10_NEW"},
    ]).to_csv(out2 / "gn_division_master_dataset.csv", index=False)
    pd.DataFrame([
        {"Business_ID": "B2", "Business_Name": "Hotel B", "Business_Category": "Accommodation", "GPS_Latitude": 6.004, "GPS_Longitude": 80.004, "GN_Division_ID": "LK3239005", "DS_Division_ID": "LK3239"},
    ]).to_csv(out2 / "business_records_gn.csv", index=False)

    def _fail_publish(conn, ds_id, pipeline_run_id):
        raise RuntimeError("Simulated publish_dss_batch failure")

    monkeypatch.setattr(exporter, "_publish_dss_batch_in_tx", _fail_publish)
    with pytest.raises(RuntimeError, match="Simulated publish_dss_batch failure"):
        exporter.sync_from_output_dir(output_dir=out2, gn_gdf=gn1, ds_gdf=ds1)

    # Verify RUN-1 batch marker AND RUN-1 rows were completely preserved
    batches_after = pd.read_sql_table("dss_published_batches", exporter.engine)
    assert batches_after.iloc[0]["pipeline_run_id"] == "RUN-1"
    master_after = pd.read_sql_table("gn_division_master", exporter.engine)
    assert set(master_after["pipeline_run_id"]) == {"RUN-1"}
    biz_after = pd.read_sql_table("sme_businesses", exporter.engine)
    assert list(biz_after["business_id"]) == ["B1"]
    assert list(biz_after["pipeline_run_id"]) == ["RUN-1"]
