"""
Supabase / PostgreSQL + PostGIS Exporter Module

Handles spatial database connections, normalized schema initialization,
PostGIS extension verification, and DS-scoped incremental dataset synchronization
for the Tourism SME & Spatial Data Pipeline.
"""

import os
import re
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Union
import pandas as pd
import geopandas as gpd
from dotenv import load_dotenv
from sqlalchemy import bindparam, create_engine, inspect, text
from geoalchemy2 import Geometry

from src.db_schema import (
    LEGACY_REMOVED_COLUMNS,
    ensure_normalized_schema,
    prepare_admin_ds_df,
    prepare_admin_gn_df,
    prepare_gn_master_df,
    prepare_pipeline_runs_df,
    prepare_poi_dfs,
    prepare_sme_business_dfs,
    reset_normalized_schema,
)

# Load environment variables
load_dotenv()


class SupabasePostGISExporter:
    """
    Manages connection and normalized spatial data export to Supabase / PostgreSQL + PostGIS database.
    """

    DS_ID_COLUMNS = ("ds_id", "DS_Division_ID")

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

    def _log(self, msg: str, level: str = "info") -> None:
        if self.logger:
            getattr(self.logger, level)(msg)
        else:
            print(f"[{level.upper()}] {msg}")

    def _is_postgres(self) -> bool:
        return self.engine.dialect.name == "postgresql"

    def _get_schema_name(self) -> Optional[str]:
        return "public" if self._is_postgres() else None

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

    def _find_ds_column(
        self, df: pd.DataFrame, table_name: str, schema_name: Optional[str]
    ) -> Optional[str]:
        inspector = inspect(self.engine)
        if not inspector.has_table(table_name, schema=schema_name):
            return None
        db_cols = {col["name"] for col in inspector.get_columns(table_name, schema=schema_name)}
        for col in self.DS_ID_COLUMNS:
            if col in df.columns and col in db_cols:
                return col
        return None

    def _delete_matching_rows(
        self,
        conn: Any,
        table_name: str,
        schema_name: Optional[str],
        col_name: str,
        values: Sequence[Any],
    ) -> int:
        clean_vals = [
            v.item() if hasattr(v, "item") else v
            for v in dict.fromkeys(values)
            if v is not None and not pd.isna(v)
        ]
        if not clean_vals:
            return 0
        preparer = self.engine.dialect.identifier_preparer
        quoted_table = (
            f"{preparer.quote_identifier(schema_name)}.{preparer.quote_identifier(table_name)}"
            if schema_name
            else preparer.quote_identifier(table_name)
        )
        quoted_col = preparer.quote_identifier(col_name)
        stmt = text(f"DELETE FROM {quoted_table} WHERE {quoted_col} IN :vals").bindparams(
            bindparam("vals", expanding=True)
        )
        total_deleted = 0
        chunk_size = 500
        for i in range(0, len(clean_vals), chunk_size):
            chunk = clean_vals[i : i + chunk_size]
            res = conn.execute(stmt, {"vals": chunk})
            if res.rowcount is not None and res.rowcount > 0:
                total_deleted += res.rowcount
        return total_deleted

    def _execute_export(
        self,
        df: pd.DataFrame,
        table_name: str,
        if_exists: str,
        writer_fn: Callable[[Any, str, Optional[str]], None],
    ) -> None:
        """
        Executes table export with support for 'upsert_ds' (delete matching DS rows
        then append atomically), 'append', or 'replace'.
        """
        schema_name = self._get_schema_name()
        if if_exists != "upsert_ds":
            writer_fn(self.engine, if_exists, schema_name)
            return

        inspector = inspect(self.engine)
        if not inspector.has_table(table_name, schema=schema_name):
            writer_fn(self.engine, "replace", schema_name)
            return

        ds_col = self._find_ds_column(df, table_name, schema_name)
        if ds_col is None:
            self._log(
                f"Table '{table_name}' exists without a shared DS division ID column; replacing table.",
                level="warning",
            )
            writer_fn(self.engine, "replace", schema_name)
            return

        ds_ids = [
            v.item() if hasattr(v, "item") else v
            for v in df[ds_col].dropna().unique()
        ]
        with self.engine.begin() as conn:
            deleted = self._delete_matching_rows(conn, table_name, schema_name, ds_col, ds_ids)
            if deleted > 0:
                self._log(
                    f"Removed {deleted} existing row(s) from '{table_name}' for "
                    f"{len(ds_ids)} DS division(s) before append."
                )
            writer_fn(conn, "append", schema_name)

    def export_gdf(
        self,
        gdf: gpd.GeoDataFrame,
        table_name: str,
        target_srid: int = 4326,
        if_exists: str = "upsert_ds"
    ) -> bool:
        """
        Exports a GeoDataFrame to PostGIS, ensuring correct CRS transformation.
        Defaults to 'upsert_ds' to replace only matching DS divisions and preserve others.
        """
        if gdf.empty:
            self._log(f"Skipping export for '{table_name}': GeoDataFrame is empty.", level="warning")
            return False

        try:
            export_gdf = gdf.copy()
            if table_name == "gn_division_master":
                export_gdf = export_gdf.drop(columns=list(LEGACY_REMOVED_COLUMNS), errors="ignore")

            # Ensure CRS is set and reproject to target_srid (default EPSG:4326 WGS84 for cloud PostGIS)
            if export_gdf.crs is not None and export_gdf.crs.to_epsg() != target_srid:
                export_gdf = export_gdf.to_crs(epsg=target_srid)
            elif export_gdf.crs is None:
                export_gdf = export_gdf.set_crs(epsg=target_srid)

            geom_col = export_gdf.geometry.name
            geom_type = export_gdf.geometry.geom_type.iloc[0].upper()

            self._log(f"Exporting GeoDataFrame to PostGIS table '{table_name}' ({len(export_gdf)} rows, {geom_type}, SRID {target_srid}, mode={if_exists})...")

            def _write(con: Any, mode: str, schema_name: Optional[str]) -> None:
                export_gdf.to_postgis(
                    name=table_name,
                    con=con,
                    if_exists=mode,
                    index=False,
                    schema=schema_name,
                    dtype={geom_col: Geometry(geometry_type=geom_type, srid=target_srid)}
                )

            self._execute_export(export_gdf, table_name, if_exists, _write)
            self._log(f"[OK] Successfully exported '{table_name}' to PostGIS.")
            return True
        except Exception as e:
            self._log(f"Failed to export GeoDataFrame to '{table_name}': {e}", level="error")
            raise e

    def export_df(
        self,
        df: pd.DataFrame,
        table_name: str,
        if_exists: str = "upsert_ds"
    ) -> bool:
        """
        Exports a standard pandas DataFrame to PostgreSQL.
        Defaults to 'upsert_ds' to replace only matching DS divisions and preserve others.
        """
        if df.empty:
            self._log(f"Skipping export for '{table_name}': DataFrame is empty.", level="warning")
            return False

        try:
            export_df = df.drop(columns=list(LEGACY_REMOVED_COLUMNS), errors="ignore") if table_name == "gn_division_master" else df
            self._log(f"Exporting DataFrame to PostgreSQL table '{table_name}' ({len(export_df)} rows, mode={if_exists})...")

            def _write(con: Any, mode: str, schema_name: Optional[str]) -> None:
                export_df.to_sql(
                    name=table_name,
                    con=con,
                    if_exists=mode,
                    index=False,
                    schema=schema_name
                )

            self._execute_export(export_df, table_name, if_exists, _write)
            self._log(f"[OK] Successfully exported '{table_name}' to PostgreSQL.")
            return True
        except Exception as e:
            self._log(f"Failed to export DataFrame to '{table_name}': {e}", level="error")
            raise e

    @staticmethod
    def _df_to_records(df: pd.DataFrame) -> List[Dict[str, Any]]:
        records: List[Dict[str, Any]] = []
        for row in df.to_dict(orient="records"):
            cleaned: Dict[str, Any] = {}
            for k, v in row.items():
                if v is None or pd.isna(v):
                    cleaned[k] = None
                elif isinstance(v, pd.Timestamp):
                    cleaned[k] = v.isoformat()
                elif hasattr(v, "item"):
                    cleaned[k] = v.item()
                else:
                    cleaned[k] = v
            records.append(cleaned)
        return records

    def _upsert_records(
        self,
        conn: Any,
        table_name: str,
        records: List[Dict[str, Any]],
        insert_cols: Sequence[str],
        conflict_cols: Sequence[str],
        update_exprs: Optional[Dict[str, str]] = None,
        value_exprs: Optional[Dict[str, str]] = None,
    ) -> None:
        if not records:
            return
        schema_name = self._get_schema_name()
        preparer = self.engine.dialect.identifier_preparer
        qualified = (
            f"{preparer.quote_identifier(schema_name)}.{preparer.quote_identifier(table_name)}"
            if schema_name
            else preparer.quote_identifier(table_name)
        )
        col_list = ", ".join(preparer.quote_identifier(c) for c in insert_cols)
        conflict_list = ", ".join(preparer.quote_identifier(c) for c in conflict_cols)

        if update_exprs:
            assignments = ", ".join(
                f"{preparer.quote_identifier(col)} = {expr}"
                for col, expr in update_exprs.items()
            )
            conflict_action = f"DO UPDATE SET {assignments}"
        else:
            conflict_action = "DO NOTHING"

        param_re = re.compile(r":([a-zA-Z_][a-zA-Z0-9_]*)")
        # Keep bind parameters well below SQLite (999/32766) and PostgreSQL (65535) limits
        cols_per_row = max(1, len(insert_cols))
        chunk_size = 250 if self._is_postgres() else max(1, min(200, 900 // cols_per_row))

        for i in range(0, len(records), chunk_size):
            chunk = records[i : i + chunk_size]
            row_placeholders: List[str] = []
            params: Dict[str, Any] = {}
            for row_idx, rec in enumerate(chunk):
                ph_cols: List[str] = []
                for col in insert_cols:
                    if value_exprs and col in value_exprs:
                        expr = value_exprs[col]
                        for ref in param_re.findall(expr):
                            params[f"{ref}_{row_idx}"] = rec.get(ref)
                        ph_cols.append(param_re.sub(lambda m: f":{m.group(1)}_{row_idx}", expr))
                    else:
                        pname = f"{col}_{row_idx}"
                        params[pname] = rec.get(col)
                        ph_cols.append(f":{pname}")
                row_placeholders.append(f"({', '.join(ph_cols)})")

            stmt = text(
                f"INSERT INTO {qualified} ({col_list}) VALUES {', '.join(row_placeholders)} "
                f"ON CONFLICT ({conflict_list}) {conflict_action}"
            )
            conn.execute(stmt, params)

    def _sync_admin_ds(self, conn: Any, ds_df: pd.DataFrame) -> bool:
        if ds_df.empty:
            return False
        is_pg = self._is_postgres()
        insert_cols = [
            "ds_id", "ds_name", "district_name", "destination_type",
            "boundary_source", "boundary_version_date",
            *(["geometry"] if is_pg else []),
        ]
        value_exprs = (
            {"geometry": "ST_GeomFromText(CAST(:geom_wkt AS TEXT), 4326)"}
            if is_pg
            else None
        )
        update_exprs = {
            "ds_name": "COALESCE(EXCLUDED.ds_name, admin_ds_divisions.ds_name)",
            "district_name": "COALESCE(EXCLUDED.district_name, admin_ds_divisions.district_name)",
            "destination_type": (
                "COALESCE(NULLIF(EXCLUDED.destination_type, 'Unknown'), "
                "admin_ds_divisions.destination_type, EXCLUDED.destination_type)"
            ),
            "boundary_source": "COALESCE(EXCLUDED.boundary_source, admin_ds_divisions.boundary_source)",
            "boundary_version_date": "COALESCE(EXCLUDED.boundary_version_date, admin_ds_divisions.boundary_version_date)",
        }
        if is_pg:
            update_exprs["geometry"] = "COALESCE(EXCLUDED.geometry, admin_ds_divisions.geometry)"

        self._upsert_records(
            conn=conn,
            table_name="admin_ds_divisions",
            records=self._df_to_records(ds_df),
            insert_cols=insert_cols,
            conflict_cols=["ds_id"],
            update_exprs=update_exprs,
            value_exprs=value_exprs,
        )
        return True

    def _sync_admin_gn(self, conn: Any, gn_df: pd.DataFrame) -> bool:
        if gn_df.empty:
            return False
        is_pg = self._is_postgres()
        insert_cols = [
            "gn_id", "ds_id", "gn_name", "gn_point_on_surface_lat",
            "gn_point_on_surface_lon", "boundary_source", "boundary_version_date",
            *(["geometry"] if is_pg else []),
        ]
        value_exprs = (
            {"geometry": "ST_GeomFromText(CAST(:geom_wkt AS TEXT), 4326)"}
            if is_pg
            else None
        )
        update_exprs = {
            "ds_id": "EXCLUDED.ds_id",
            "gn_name": "COALESCE(EXCLUDED.gn_name, admin_gn_boundaries.gn_name)",
            "gn_point_on_surface_lat": "COALESCE(EXCLUDED.gn_point_on_surface_lat, admin_gn_boundaries.gn_point_on_surface_lat)",
            "gn_point_on_surface_lon": "COALESCE(EXCLUDED.gn_point_on_surface_lon, admin_gn_boundaries.gn_point_on_surface_lon)",
            "boundary_source": "COALESCE(EXCLUDED.boundary_source, admin_gn_boundaries.boundary_source)",
            "boundary_version_date": "COALESCE(EXCLUDED.boundary_version_date, admin_gn_boundaries.boundary_version_date)",
        }
        if is_pg:
            update_exprs["geometry"] = "COALESCE(EXCLUDED.geometry, admin_gn_boundaries.geometry)"

        self._upsert_records(
            conn=conn,
            table_name="admin_gn_boundaries",
            records=self._df_to_records(gn_df),
            insert_cols=insert_cols,
            conflict_cols=["gn_id"],
            update_exprs=update_exprs,
            value_exprs=value_exprs,
        )
        return True

    def _sync_pipeline_runs(
        self, conn: Any, master_df: Optional[pd.DataFrame], ds_ids: Optional[List[str]] = None
    ) -> None:
        runs_df = prepare_pipeline_runs_df(master_df, ds_ids=ds_ids)
        if runs_df.empty:
            return
        value_exprs = {"ds_ids": "CAST(:ds_ids AS JSONB)"} if self._is_postgres() else None
        self._upsert_records(
            conn=conn,
            table_name="pipeline_runs",
            records=self._df_to_records(runs_df),
            insert_cols=["pipeline_run_id", "source_name", "data_collection_date", "ds_ids"],
            conflict_cols=["pipeline_run_id"],
            update_exprs={
                "source_name": "COALESCE(EXCLUDED.source_name, pipeline_runs.source_name)",
                "data_collection_date": "COALESCE(EXCLUDED.data_collection_date, pipeline_runs.data_collection_date)",
                "ds_ids": "COALESCE(EXCLUDED.ds_ids, pipeline_runs.ds_ids)",
            },
            value_exprs=value_exprs,
        )

    def _sync_gn_master(self, conn: Any, master_df: pd.DataFrame, if_exists: str) -> bool:
        clean_master = prepare_gn_master_df(master_df)
        if clean_master.empty:
            return False

        schema_name = self._get_schema_name()
        if if_exists == "upsert_ds":
            self._delete_matching_rows(
                conn, "gn_division_master", schema_name, "ds_id", clean_master["ds_id"].tolist()
            )
            self._delete_matching_rows(
                conn, "gn_division_master", schema_name, "gn_id", clean_master["gn_id"].tolist()
            )

        clean_master.to_sql(
            name="gn_division_master",
            con=conn,
            if_exists="append",
            index=False,
            schema=schema_name,
            method="multi",
            chunksize=250 if self._is_postgres() else 20,
        )
        return True

    def _sync_businesses(
        self,
        conn: Any,
        biz_df: pd.DataFrame,
        if_exists: str,
        pipeline_run_id: Optional[str] = None,
    ) -> Dict[str, bool]:
        businesses_df, cats_df = prepare_sme_business_dfs(biz_df, pipeline_run_id=pipeline_run_id)
        if businesses_df.empty:
            return {"sme_businesses": False, "sme_business_categories": False}

        schema_name = self._get_schema_name()
        is_pg = self._is_postgres()

        if if_exists == "upsert_ds":
            ds_ids = businesses_df["ds_id"].tolist()
            biz_ids = businesses_df["business_id"].tolist()
            self._delete_matching_rows(conn, "sme_business_categories", schema_name, "ds_id", ds_ids)
            self._delete_matching_rows(conn, "sme_business_categories", schema_name, "business_id", biz_ids)
            self._delete_matching_rows(conn, "sme_businesses", schema_name, "ds_id", ds_ids)
            self._delete_matching_rows(conn, "sme_businesses", schema_name, "business_id", biz_ids)

        biz_cols = [
            "business_id", "pipeline_run_id", "business_name", "gps_latitude", "gps_longitude",
            "gn_id", "ds_id", "assignment_method", "google_rating",
            "review_count", "business_status", "data_collection_at", "data_source",
            *(["geometry"] if is_pg else []),
        ]
        value_exprs = None
        if is_pg:
            value_exprs = {
                "geometry": (
                    "CASE WHEN CAST(:gps_longitude AS DOUBLE PRECISION) IS NOT NULL "
                    "AND CAST(:gps_latitude AS DOUBLE PRECISION) IS NOT NULL "
                    "THEN ST_SetSRID(ST_MakePoint(CAST(:gps_longitude AS DOUBLE PRECISION), "
                    "CAST(:gps_latitude AS DOUBLE PRECISION)), 4326) ELSE NULL END"
                )
            }

        self._upsert_records(
            conn=conn,
            table_name="sme_businesses",
            records=self._df_to_records(businesses_df),
            insert_cols=biz_cols,
            conflict_cols=["business_id"],
            update_exprs={c: f"EXCLUDED.{c}" for c in biz_cols if c != "business_id"},
            value_exprs=value_exprs,
        )

        cats_ok = False
        if not cats_df.empty:
            self._upsert_records(
                conn=conn,
                table_name="sme_business_categories",
                records=self._df_to_records(cats_df),
                insert_cols=["business_id", "business_category", "ds_id"],
                conflict_cols=["business_id", "business_category"],
                update_exprs={"ds_id": "EXCLUDED.ds_id"},
            )
            cats_ok = True

        return {"sme_businesses": True, "sme_business_categories": cats_ok}

    def _sync_pois(
        self,
        conn: Any,
        poi_df: pd.DataFrame,
        if_exists: str,
        pipeline_run_id: Optional[str] = None,
    ) -> Dict[str, bool]:
        licenses_df, pois_df, intersections_df = prepare_poi_dfs(poi_df, pipeline_run_id=pipeline_run_id)
        if pois_df.empty:
            return {"ds_poi_attractions": False, "poi_gn_intersections": False}

        schema_name = self._get_schema_name()
        is_pg = self._is_postgres()

        if not licenses_df.empty:
            self._upsert_records(
                conn=conn,
                table_name="data_licenses",
                records=self._df_to_records(licenses_df),
                insert_cols=["license_code", "attribution_text"],
                conflict_cols=["license_code"],
                update_exprs={"attribution_text": "EXCLUDED.attribution_text"},
            )

        if if_exists == "upsert_ds":
            ds_ids = pois_df["ds_id"].tolist()
            self._delete_matching_rows(conn, "poi_gn_intersections", schema_name, "ds_id", ds_ids)
            clean_ds_ids = list(dict.fromkeys(ds_ids))
            preparer = self.engine.dialect.identifier_preparer
            q_pois = (
                f"{preparer.quote_identifier(schema_name)}.{preparer.quote_identifier('ds_poi_attractions')}"
                if schema_name
                else preparer.quote_identifier("ds_poi_attractions")
            )
            q_inter = (
                f"{preparer.quote_identifier(schema_name)}.{preparer.quote_identifier('poi_gn_intersections')}"
                if schema_name
                else preparer.quote_identifier("poi_gn_intersections")
            )
            del_pois_stmt = text(
                f"DELETE FROM {q_pois} WHERE ds_id IN :ds_ids "
                f"AND osm_uid NOT IN (SELECT osm_uid FROM {q_inter})"
            ).bindparams(bindparam("ds_ids", expanding=True))
            conn.execute(del_pois_stmt, {"ds_ids": clean_ds_ids})

        poi_cols = [
            "osm_uid", "pipeline_run_id", "osm_element_type", "osm_element_id", "poi_name",
            "poi_group", "poi_subtype", "poi_point_on_surface_lat",
            "poi_point_on_surface_lon", "poi_area_km2", "geometry_type",
            "primary_gn_id", "ds_id", "raw_osm_tags", "osm_extraction_at",
            "license_code",
            *(["geometry"] if is_pg else []),
        ]
        value_exprs: Dict[str, str] = {}
        if is_pg:
            value_exprs["raw_osm_tags"] = "CAST(:raw_osm_tags AS JSONB)"
            value_exprs["geometry"] = (
                "CASE WHEN CAST(:poi_point_on_surface_lon AS DOUBLE PRECISION) IS NOT NULL "
                "AND CAST(:poi_point_on_surface_lat AS DOUBLE PRECISION) IS NOT NULL "
                "THEN ST_SetSRID(ST_MakePoint(CAST(:poi_point_on_surface_lon AS DOUBLE PRECISION), "
                "CAST(:poi_point_on_surface_lat AS DOUBLE PRECISION)), 4326) ELSE NULL END"
            )

        self._upsert_records(
            conn=conn,
            table_name="ds_poi_attractions",
            records=self._df_to_records(pois_df),
            insert_cols=poi_cols,
            conflict_cols=["osm_uid"],
            update_exprs={c: f"EXCLUDED.{c}" for c in poi_cols if c != "osm_uid"},
            value_exprs=value_exprs or None,
        )

        intersections_ok = False
        if not intersections_df.empty:
            self._upsert_records(
                conn=conn,
                table_name="poi_gn_intersections",
                records=self._df_to_records(intersections_df),
                insert_cols=["osm_uid", "gn_id", "ds_id"],
                conflict_cols=["osm_uid", "gn_id"],
                update_exprs={"ds_id": "EXCLUDED.ds_id"},
            )
            intersections_ok = True

        return {"ds_poi_attractions": True, "poi_gn_intersections": intersections_ok}

    def sync_from_output_dir(
        self,
        output_dir: Union[str, Path] = "output",
        gn_gdf: Optional[gpd.GeoDataFrame] = None,
        ds_gdf: Optional[gpd.GeoDataFrame] = None,
        if_exists: str = "upsert_ds",
        reset_schema: bool = False,
    ) -> Dict[str, bool]:
        """
        Reads generated output CSVs and boundary GeoDataFrames, syncing all layers
        into the normalized Supabase PostGIS schema in foreign-key dependency order.
        """
        out_path = Path(output_dir)
        results: Dict[str, bool] = {}

        if self._is_postgres():
            self.verify_postgis()

        if reset_schema or if_exists == "replace":
            reset_normalized_schema(self.engine, logger=self.logger)
        else:
            ensure_normalized_schema(self.engine, logger=self.logger)

        master_csv = out_path / "gn_division_master_dataset.csv"
        biz_csv = out_path / "business_records_gn.csv"
        poi_csv = out_path / "ds_poi_attraction_master.csv"

        def _safe_read_csv(csv_path: Path) -> Optional[pd.DataFrame]:
            if not csv_path.exists() or csv_path.stat().st_size == 0:
                if csv_path.exists():
                    self._log(f"Skipping empty CSV file: {csv_path}", level="warning")
                return None
            try:
                return pd.read_csv(csv_path)
            except pd.errors.EmptyDataError:
                self._log(f"Skipping CSV with no columns: {csv_path}", level="warning")
                return None

        master_df = _safe_read_csv(master_csv)
        biz_df = _safe_read_csv(biz_csv)
        poi_df = _safe_read_csv(poi_csv)

        admin_ds_df = prepare_admin_ds_df(
            gn_gdf=gn_gdf, ds_gdf=ds_gdf, master_df=master_df, biz_df=biz_df, poi_df=poi_df
        )
        admin_gn_df = prepare_admin_gn_df(
            gn_gdf=gn_gdf, master_df=master_df, biz_df=biz_df, poi_df=poi_df
        )

        pipeline_run_id: Optional[str] = None
        if master_df is not None and not master_df.empty and "pipeline_run_id" in master_df.columns:
            run_vals = master_df["pipeline_run_id"].dropna()
            if not run_vals.empty:
                pipeline_run_id = str(run_vals.iloc[0]).strip() or None

        synced_ds_ids = admin_ds_df["ds_id"].dropna().astype(str).tolist() if not admin_ds_df.empty else []

        with self.engine.begin() as conn:
            if not admin_ds_df.empty:
                results["admin_ds_divisions"] = self._sync_admin_ds(conn, admin_ds_df)
            if not admin_gn_df.empty:
                results["admin_gn_boundaries"] = self._sync_admin_gn(conn, admin_gn_df)
            if master_df is not None and not master_df.empty:
                self._sync_pipeline_runs(conn, master_df, ds_ids=synced_ds_ids)
                results["gn_division_master"] = self._sync_gn_master(conn, master_df, if_exists=if_exists)
            if biz_df is not None and not biz_df.empty:
                results.update(self._sync_businesses(conn, biz_df, if_exists=if_exists, pipeline_run_id=pipeline_run_id))
            if poi_df is not None and not poi_df.empty:
                results.update(self._sync_pois(conn, poi_df, if_exists=if_exists, pipeline_run_id=pipeline_run_id))

        self._log(f"[OK] Normalized database sync complete: {results}")
        return results
