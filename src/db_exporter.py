"""
Supabase / PostgreSQL + PostGIS Exporter Module

Handles spatial database connections, schema initialization, PostGIS extension verification,
and automatic dataset synchronization for the Tourism SME & Spatial Data Pipeline.
"""

import os
from pathlib import Path
from typing import Optional, Dict, Any, Union
import pandas as pd
import geopandas as gpd
from dotenv import load_dotenv
from sqlalchemy import create_engine, text, inspect
from geoalchemy2 import Geometry

# Load environment variables
load_dotenv()


class SupabasePostGISExporter:
    """
    Manages connection and spatial data export to Supabase / PostgreSQL + PostGIS database.
    """

    def __init__(self, db_url: Optional[str] = None, logger: Optional[Any] = None):
        self.logger = logger
        self.db_url = db_url or os.getenv("SUPABASE_DB_URL") or os.getenv("DATABASE_URL")
        
        if not self.db_url:
            raise ValueError(
                "Database URL not found. Please set SUPABASE_DB_URL in your .env file or environment."
            )
        
        # Ensure psycopg2 connection prefix if generic postgresql URI
        if self.db_url.startswith("postgres://"):
            self.db_url = self.db_url.replace("postgres://", "postgresql://", 1)
            
        self.engine = create_engine(self.db_url, pool_pre_ping=True)

    def _log(self, msg: str, level: str = "info"):
        if self.logger:
            getattr(self.logger, level)(msg)
        else:
            print(f"[{level.upper()}] {msg}")

    def verify_postgis(self) -> bool:
        """
        Verifies that PostGIS extension is active on the connected PostgreSQL database.
        Attempts to auto-create extension if permissions allow.
        """
        try:
            with self.engine.connect() as conn:
                res = conn.execute(
                    text("SELECT extname FROM pg_extension WHERE extname = 'postgis';")
                ).fetchone()
                
                if res:
                    self._log("PostGIS extension verified on database.")
                    return True
                
                self._log("PostGIS extension not found. Attempting 'CREATE EXTENSION IF NOT EXISTS postgis;'...")
                conn.execute(text("CREATE EXTENSION IF NOT EXISTS postgis;"))
                conn.commit()
                self._log("PostGIS extension enabled successfully.")
                return True
        except Exception as e:
            self._log(f"Warning/Error verifying PostGIS extension: {e}", level="warning")
            return False

    def export_gdf(
        self,
        gdf: gpd.GeoDataFrame,
        table_name: str,
        target_srid: int = 4326,
        if_exists: str = "replace"
    ) -> bool:
        """
        Exports a GeoDataFrame to PostGIS, ensuring correct CRS transformation.
        """
        if gdf.empty:
            self._log(f"Skipping export for '{table_name}': GeoDataFrame is empty.", level="warning")
            return False

        try:
            export_gdf = gdf.copy()
            
            # Ensure CRS is set and reproject to target_srid (default EPSG:4326 WGS84 for cloud PostGIS)
            if export_gdf.crs is not None and export_gdf.crs.to_epsg() != target_srid:
                export_gdf = export_gdf.to_crs(epsg=target_srid)
            elif export_gdf.crs is None:
                export_gdf = export_gdf.set_crs(epsg=target_srid)

            geom_col = export_gdf.geometry.name
            geom_type = export_gdf.geometry.geom_type.iloc[0].upper()
            
            self._log(f"Exporting GeoDataFrame to PostGIS table '{table_name}' ({len(export_gdf)} rows, {geom_type}, SRID {target_srid})...")
            
            schema_name = "public" if self.engine.dialect.name == "postgresql" else None
            export_gdf.to_postgis(
                name=table_name,
                con=self.engine,
                if_exists=if_exists,
                index=False,
                schema=schema_name,
                dtype={geom_col: Geometry(geometry_type=geom_type, srid=target_srid)}
            )
            self._log(f"[OK] Successfully exported '{table_name}' to PostGIS.")
            return True
        except Exception as e:
            self._log(f"Failed to export GeoDataFrame to '{table_name}': {e}", level="error")
            raise e

    def export_df(
        self,
        df: pd.DataFrame,
        table_name: str,
        if_exists: str = "replace"
    ) -> bool:
        """
        Exports a standard pandas DataFrame to PostgreSQL.
        """
        if df.empty:
            self._log(f"Skipping export for '{table_name}': DataFrame is empty.", level="warning")
            return False

        try:
            self._log(f"Exporting DataFrame to PostgreSQL table '{table_name}' ({len(df)} rows)...")
            schema_name = "public" if self.engine.dialect.name == "postgresql" else None
            df.to_sql(
                name=table_name,
                con=self.engine,
                if_exists=if_exists,
                index=False,
                schema=schema_name
            )
            self._log(f"[OK] Successfully exported '{table_name}' to PostgreSQL.")
            return True
        except Exception as e:
            self._log(f"Failed to export DataFrame to '{table_name}': {e}", level="error")
            raise e

    def sync_from_output_dir(self, output_dir: Union[str, Path] = "output", gn_gdf: Optional[gpd.GeoDataFrame] = None) -> Dict[str, bool]:
        """
        Reads generated output CSVs and boundary GeoDataFrames, syncing all layers to Supabase PostGIS.
        """
        out_path = Path(output_dir)
        results = {}

        self.verify_postgis()

        # 1. Sync GN Master Dataset
        master_csv = out_path / "gn_division_master_dataset.csv"
        if master_csv.exists():
            master_df = pd.read_csv(master_csv)
            results["gn_division_master"] = self.export_df(master_df, "gn_division_master")
        
        # 2. Sync Business Records
        biz_csv = out_path / "business_records_gn.csv"
        if biz_csv.exists():
            biz_df = pd.read_csv(biz_csv)
            if "Latitude" in biz_df.columns and "Longitude" in biz_df.columns:
                valid_coords = biz_df.dropna(subset=["Latitude", "Longitude"])
                biz_gdf = gpd.GeoDataFrame(
                    valid_coords,
                    geometry=gpd.points_from_xy(valid_coords["Longitude"], valid_coords["Latitude"]),
                    crs="EPSG:4326"
                )
                results["sme_business_records"] = self.export_gdf(biz_gdf, "sme_business_records")
            else:
                results["sme_business_records"] = self.export_df(biz_df, "sme_business_records")

        # 3. Sync DS POI Attractions Master
        poi_csv = out_path / "ds_poi_attraction_master.csv"
        if poi_csv.exists():
            poi_df = pd.read_csv(poi_csv)
            if "Latitude" in poi_df.columns and "Longitude" in poi_df.columns:
                valid_poi = poi_df.dropna(subset=["Latitude", "Longitude"])
                poi_gdf = gpd.GeoDataFrame(
                    valid_poi,
                    geometry=gpd.points_from_xy(valid_poi["Longitude"], valid_poi["Latitude"]),
                    crs="EPSG:4326"
                )
                results["ds_poi_attractions"] = self.export_gdf(poi_gdf, "ds_poi_attractions")
            else:
                results["ds_poi_attractions"] = self.export_df(poi_df, "ds_poi_attractions")

        # 4. Sync GN Boundaries if provided
        if gn_gdf is not None and isinstance(gn_gdf, gpd.GeoDataFrame):
            results["admin_gn_boundaries"] = self.export_gdf(gn_gdf, "admin_gn_boundaries")

        return results
