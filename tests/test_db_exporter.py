"""
Unit tests for src/db_exporter.py
"""

import pytest
import pandas as pd
import geopandas as gpd
from shapely.geometry import Point
from src.db_exporter import SupabasePostGISExporter


def test_db_exporter_missing_url_raises(monkeypatch):
    monkeypatch.delenv("SUPABASE_DB_URL", raising=False)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    with pytest.raises(ValueError, match="Database URL not found"):
        SupabasePostGISExporter()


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
