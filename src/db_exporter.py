"""
Supabase / PostgreSQL + PostGIS Exporter Module

Handles spatial database connections, normalized schema initialization,
PostGIS extension verification, and DS-scoped incremental dataset synchronization
for the Tourism SME & Spatial Data Pipeline.
"""

import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Set, Union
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
    verify_dss_batch_contract,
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

        # Keep the pipeline on its declared driver across SQLAlchemy versions.
        scheme, separator, address = self.db_url.partition("://")
        if separator and scheme in {"postgres", "postgresql"}:
            self.db_url = f"postgresql+psycopg2://{address}"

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

    def _sync_gn_master(
        self,
        conn: Any,
        master_df: pd.DataFrame,
        if_exists: str,
        pipeline_run_id: Optional[str] = None,
    ) -> bool:
        clean_master = prepare_gn_master_df(master_df)
        if clean_master.empty:
            return False
        if pipeline_run_id is not None:
            clean_master["pipeline_run_id"] = pipeline_run_id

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
        biz_df: Optional[pd.DataFrame],
        if_exists: str,
        pipeline_run_id: Optional[str] = None,
        cleanup_ds_ids: Optional[Sequence[str]] = None,
    ) -> Dict[str, bool]:
        businesses_df, cats_df = (
            prepare_sme_business_dfs(biz_df, pipeline_run_id=pipeline_run_id)
            if (biz_df is not None and not biz_df.empty)
            else (pd.DataFrame(), pd.DataFrame())
        )

        schema_name = self._get_schema_name()
        is_pg = self._is_postgres()

        if if_exists == "upsert_ds":
            ds_ids = list(
                dict.fromkeys([*(cleanup_ds_ids or []), *(businesses_df["ds_id"].tolist() if not businesses_df.empty else [])])
            )
            biz_ids = businesses_df["business_id"].tolist() if not businesses_df.empty else []
            self._delete_matching_rows(conn, "sme_business_categories", schema_name, "ds_id", ds_ids)
            self._delete_matching_rows(conn, "sme_business_categories", schema_name, "business_id", biz_ids)
            self._delete_matching_rows(conn, "sme_businesses", schema_name, "ds_id", ds_ids)
            self._delete_matching_rows(conn, "sme_businesses", schema_name, "business_id", biz_ids)

        if businesses_df.empty:
            return {"sme_businesses": False, "sme_business_categories": False}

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
        poi_df: Optional[pd.DataFrame],
        if_exists: str,
        pipeline_run_id: Optional[str] = None,
        cleanup_ds_ids: Optional[Sequence[str]] = None,
    ) -> Dict[str, bool]:
        licenses_df, pois_df, intersections_df = (
            prepare_poi_dfs(poi_df, pipeline_run_id=pipeline_run_id)
            if (poi_df is not None and not poi_df.empty)
            else (pd.DataFrame(), pd.DataFrame(), pd.DataFrame())
        )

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
            clean_ds_ids = list(
                dict.fromkeys([*(cleanup_ds_ids or []), *(pois_df["ds_id"].tolist() if not pois_df.empty else [])])
            )
            if clean_ds_ids:
                self._delete_matching_rows(conn, "poi_gn_intersections", schema_name, "ds_id", clean_ds_ids)
                q_pois = self._qualify_table("ds_poi_attractions")
                q_inter = self._qualify_table("poi_gn_intersections")
                q_master = self._qualify_table("gn_division_master")
                incoming_uids = set(pois_df["osm_uid"].tolist()) if not pois_df.empty else set()
                existing_rows = conn.execute(
                    text(f"SELECT osm_uid FROM {q_pois} WHERE ds_id IN :ds_ids").bindparams(
                        bindparam("ds_ids", expanding=True)
                    ),
                    {"ds_ids": clean_ds_ids},
                ).fetchall()
                stale_uids = [r[0] for r in existing_rows if r[0] not in incoming_uids]
                if stale_uids:
                    shared_rows = conn.execute(
                        text(
                            f"SELECT osm_uid, MIN(ds_id) AS other_ds FROM {q_inter} "
                            f"WHERE osm_uid IN :uids GROUP BY osm_uid"
                        ).bindparams(bindparam("uids", expanding=True)),
                        {"uids": stale_uids},
                    ).fetchall()
                    shared_map = {r[0]: r[1] for r in shared_rows}
                    for uid, other_ds in shared_map.items():
                        other_run = conn.execute(
                            text(f"SELECT pipeline_run_id FROM {q_master} WHERE ds_id = :ds_id LIMIT 1"),
                            {"ds_id": other_ds},
                        ).scalar()
                        conn.execute(
                            text(
                                f"UPDATE {q_pois} SET ds_id = :other_ds, pipeline_run_id = :other_run "
                                f"WHERE osm_uid = :uid"
                            ),
                            {"other_ds": other_ds, "other_run": other_run, "uid": uid},
                        )
                    delete_uids = [u for u in stale_uids if u not in shared_map]
                    if delete_uids:
                        self._delete_matching_rows(conn, "ds_poi_attractions", schema_name, "osm_uid", delete_uids)

        if pois_df.empty:
            return {"ds_poi_attractions": False, "poi_gn_intersections": False}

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

    def _qualify_table(self, table_name: str) -> str:
        schema_name = self._get_schema_name()
        preparer = self.engine.dialect.identifier_preparer
        return (
            f"{preparer.quote_identifier(schema_name)}.{preparer.quote_identifier(table_name)}"
            if schema_name
            else preparer.quote_identifier(table_name)
        )

    def _ensure_ds_row_exists(self, ds_id: str) -> None:
        q_ds = self._qualify_table("admin_ds_divisions")
        with self.engine.begin() as conn:
            conn.execute(
                text(f"INSERT INTO {q_ds} (ds_id) VALUES (:ds_id) ON CONFLICT (ds_id) DO NOTHING"),
                {"ds_id": ds_id},
            )

    def _lock_ds_row(self, conn: Any, ds_id: str) -> None:
        q_ds = self._qualify_table("admin_ds_divisions")
        sql = f"SELECT ds_id FROM {q_ds} WHERE ds_id = :ds_id"
        if self._is_postgres():
            sql += " FOR UPDATE"
        row = conn.execute(text(sql), {"ds_id": ds_id}).fetchone()
        if row is None:
            raise RuntimeError(f"Failed to lock admin_ds_divisions row for ds_id='{ds_id}'.")

    @staticmethod
    def _resolve_ds_run_id(ds_id: str, master_ds: Optional[pd.DataFrame]) -> Optional[str]:
        if master_ds is None or master_ds.empty:
            return None
        if "pipeline_run_id" in master_ds.columns:
            run_ids = sorted(
                {
                    str(v).strip()
                    for v in master_ds["pipeline_run_id"].dropna().tolist()
                    if str(v).strip()
                }
            )
            if len(run_ids) > 1:
                raise ValueError(
                    f"DS '{ds_id}' contains multiple pipeline_run_id values: {run_ids}"
                )
            if len(run_ids) == 1:
                return run_ids[0]
        return f"RUN-{datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S')}"

    def _validate_ds_gn_coverage(
        self,
        ds_id: str,
        master_ds: pd.DataFrame,
        gn_ds: Optional[gpd.GeoDataFrame],
        existing_db_gns: Set[str],
        pipeline_run_id: str,
    ) -> None:
        clean_master = prepare_gn_master_df(master_ds)
        if clean_master.empty:
            raise ValueError(f"Cannot publish DS '{ds_id}': gn_division_master is empty.")

        written_gns = {
            str(v).strip().upper()
            for v in clean_master["gn_id"].dropna().tolist()
            if str(v).strip()
        }
        if not written_gns:
            raise ValueError(f"Cannot publish DS '{ds_id}': no valid gn_id values in gn_division_master.")

        if gn_ds is not None and not gn_ds.empty:
            expected_gns = {
                str(v).strip().upper()
                for v in gn_ds["GN_Division_ID"].dropna().tolist()
                if str(v).strip()
            }
        else:
            expected_gns = existing_db_gns

        if expected_gns:
            missing_gns = expected_gns - written_gns
            if missing_gns:
                raise ValueError(
                    f"Cannot publish DS '{ds_id}': gn_division_master is missing "
                    f"{len(missing_gns)} expected GN division(s): {sorted(missing_gns)[:10]}"
                )

        if not pipeline_run_id:
            raise ValueError(f"Cannot publish DS '{ds_id}': pipeline_run_id is missing.")

    def _publish_dss_batch_in_tx(self, conn: Any, ds_id: str, pipeline_run_id: str) -> None:
        if self._is_postgres():
            conn.execute(
                text("SELECT public.publish_dss_batch(:target_ds, :target_run)"),
                {"target_ds": ds_id, "target_run": pipeline_run_id},
            )
            return

        # SQLite mirror of supabase_batch_contract.sql for local unit tests
        gn_stats = conn.execute(
            text(
                "SELECT count(*), "
                "SUM(CASE WHEN pipeline_run_id IS NOT :run_id THEN 1 ELSE 0 END) "
                "FROM gn_division_master WHERE ds_id = :ds_id"
            ),
            {"ds_id": ds_id, "run_id": pipeline_run_id},
        ).fetchone()
        gn_count, wrong_gn = int(gn_stats[0] or 0), int(gn_stats[1] or 0)
        if gn_count == 0 or wrong_gn > 0:
            raise RuntimeError("GN master is empty or contains rows outside the published run")

        biz_stats = conn.execute(
            text(
                "SELECT count(*), "
                "SUM(CASE WHEN pipeline_run_id IS NOT :run_id THEN 1 ELSE 0 END) "
                "FROM sme_businesses WHERE ds_id = :ds_id"
            ),
            {"ds_id": ds_id, "run_id": pipeline_run_id},
        ).fetchone()
        biz_count, wrong_biz = int(biz_stats[0] or 0), int(biz_stats[1] or 0)
        if wrong_biz > 0:
            raise RuntimeError("Business evidence contains rows outside the published run")

        poi_stats = conn.execute(
            text(
                "SELECT count(*), "
                "SUM(CASE WHEN pipeline_run_id IS NOT :run_id THEN 1 ELSE 0 END) "
                "FROM ds_poi_attractions WHERE ds_id = :ds_id"
            ),
            {"ds_id": ds_id, "run_id": pipeline_run_id},
        ).fetchone()
        poi_count, wrong_poi = int(poi_stats[0] or 0), int(poi_stats[1] or 0)
        if wrong_poi > 0:
            raise RuntimeError("POI evidence contains rows outside the published run")

        cat_count = int(
            conn.execute(
                text(
                    "SELECT count(*) FROM sme_business_categories c "
                    "JOIN sme_businesses b ON b.business_id = c.business_id "
                    "WHERE b.ds_id = :ds_id"
                ),
                {"ds_id": ds_id},
            ).scalar()
            or 0
        )
        inter_count = int(
            conn.execute(
                text(
                    "SELECT count(*) FROM poi_gn_intersections i "
                    "JOIN ds_poi_attractions p ON p.osm_uid = i.osm_uid "
                    "WHERE p.ds_id = :ds_id"
                ),
                {"ds_id": ds_id},
            ).scalar()
            or 0
        )

        conn.execute(
            text(
                "INSERT INTO dss_published_batches "
                "(ds_id, pipeline_run_id, published_at, gn_rows, business_rows, category_rows, poi_rows, intersection_rows) "
                "VALUES (:ds_id, :run_id, :pub_at, :gn_rows, :biz_rows, :cat_rows, :poi_rows, :inter_rows) "
                "ON CONFLICT (ds_id) DO UPDATE SET "
                "pipeline_run_id = EXCLUDED.pipeline_run_id, "
                "published_at = EXCLUDED.published_at, "
                "gn_rows = EXCLUDED.gn_rows, "
                "business_rows = EXCLUDED.business_rows, "
                "category_rows = EXCLUDED.category_rows, "
                "poi_rows = EXCLUDED.poi_rows, "
                "intersection_rows = EXCLUDED.intersection_rows"
            ),
            {
                "ds_id": ds_id,
                "run_id": pipeline_run_id,
                "pub_at": datetime.now(timezone.utc).isoformat(),
                "gn_rows": gn_count,
                "biz_rows": biz_count,
                "cat_rows": cat_count,
                "poi_rows": poi_count,
                "inter_rows": inter_count,
            },
        )

    def _publish_single_ds(
        self,
        ds_id: str,
        gn_ds: Optional[gpd.GeoDataFrame],
        ds_row_gdf: Optional[gpd.GeoDataFrame],
        master_ds: Optional[pd.DataFrame],
        biz_ds: Optional[pd.DataFrame],
        poi_ds: Optional[pd.DataFrame],
        all_run_ds_ids: Dict[str, List[str]],
        if_exists: str,
    ) -> Dict[str, bool]:
        """
        Executes all persistence writes, GN coverage validation, and publish_dss_batch
        within a single database transaction for one DS division.
        """
        res: Dict[str, bool] = {}
        is_batch_publish = master_ds is not None and not master_ds.empty
        pipeline_run_id = self._resolve_ds_run_id(ds_id, master_ds)

        if is_batch_publish and pipeline_run_id:
            master_ds = master_ds.copy()
            master_ds["pipeline_run_id"] = pipeline_run_id

        admin_ds_df = prepare_admin_ds_df(
            gn_gdf=gn_ds, ds_gdf=ds_row_gdf, master_df=master_ds, biz_df=biz_ds, poi_df=poi_ds
        )
        admin_gn_df = prepare_admin_gn_df(
            gn_gdf=gn_ds, master_df=master_ds, biz_df=biz_ds, poi_df=poi_ds
        )

        self._ensure_ds_row_exists(ds_id)
        q_gn_tbl = self._qualify_table("admin_gn_boundaries")

        with self.engine.begin() as conn:
            # 1. Lock the selected admin_ds_divisions row before writing
            self._lock_ds_row(conn, ds_id)

            existing_db_gns = {
                str(r[0]).strip().upper()
                for r in conn.execute(
                    text(f"SELECT gn_id FROM {q_gn_tbl} WHERE ds_id = :ds_id"),
                    {"ds_id": ds_id},
                ).fetchall()
                if r[0]
            }

            if not admin_ds_df.empty:
                res["admin_ds_divisions"] = self._sync_admin_ds(conn, admin_ds_df)
            if not admin_gn_df.empty:
                res["admin_gn_boundaries"] = self._sync_admin_gn(conn, admin_gn_df)

            if is_batch_publish and pipeline_run_id:
                run_ds_list = all_run_ds_ids.get(pipeline_run_id) or [ds_id]
                self._sync_pipeline_runs(conn, master_ds, ds_ids=run_ds_list)
                self._validate_ds_gn_coverage(ds_id, master_ds, gn_ds, existing_db_gns, pipeline_run_id)
                res["gn_division_master"] = self._sync_gn_master(
                    conn, master_ds, if_exists=if_exists, pipeline_run_id=pipeline_run_id
                )

            cleanup_ids = [ds_id] if (is_batch_publish and if_exists == "upsert_ds") else None
            biz_res = self._sync_businesses(
                conn,
                biz_ds,
                if_exists=if_exists,
                pipeline_run_id=pipeline_run_id,
                cleanup_ds_ids=cleanup_ids,
            )
            if biz_ds is not None and not biz_ds.empty:
                res.update(biz_res)

            poi_res = self._sync_pois(
                conn,
                poi_ds,
                if_exists=if_exists,
                pipeline_run_id=pipeline_run_id,
                cleanup_ds_ids=cleanup_ids,
            )
            if poi_ds is not None and not poi_ds.empty:
                res.update(poi_res)

            if is_batch_publish and pipeline_run_id:
                self._publish_dss_batch_in_tx(conn, ds_id, pipeline_run_id)
                res["dss_published_batches"] = True
                self._log(f"[OK] Published DSS batch for DS={ds_id}, Run={pipeline_run_id}.")

        return res

    def sync_from_output_dir(
        self,
        output_dir: Union[str, Path] = "output",
        gn_gdf: Optional[gpd.GeoDataFrame] = None,
        ds_gdf: Optional[gpd.GeoDataFrame] = None,
        if_exists: str = "upsert_ds",
        reset_schema: bool = False,
        *,
        prepare_schema: bool = True,
    ) -> Dict[str, bool]:
        """
        Reads generated output CSVs and boundary GeoDataFrames, syncing all layers
        into the normalized Supabase PostGIS schema in one transaction per DS division.
        """
        out_path = Path(output_dir)
        results: Dict[str, bool] = {}

        if prepare_schema:
            if self._is_postgres():
                self.verify_postgis()
            if reset_schema or if_exists == "replace":
                reset_normalized_schema(self.engine, logger=self.logger)
            else:
                ensure_normalized_schema(self.engine, logger=self.logger)
        elif reset_schema or if_exists == "replace":
            raise ValueError("Replacing the database schema requires schema preparation.")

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

        def _norm_ds_col(df: Optional[pd.DataFrame], col: str) -> Optional[pd.DataFrame]:
            if df is None or df.empty or col not in df.columns:
                return df
            out = df.copy()
            out[col] = out[col].astype(str).str.strip().str.upper()
            return out

        master_df = _norm_ds_col(master_df, "ds_id")
        biz_df = _norm_ds_col(biz_df, "DS_Division_ID")
        poi_df = _norm_ds_col(poi_df, "DS_Division_ID")

        if master_df is not None and not master_df.empty and self._is_postgres():
            verify_dss_batch_contract(self.engine, logger=self.logger)

        def _col_ds_ids(df: Optional[pd.DataFrame], col: str) -> Set[str]:
            if df is None or df.empty or col not in df.columns:
                return set()
            return {
                str(v).strip().upper()
                for v in df[col].dropna().tolist()
                if str(v).strip() and str(v).strip().upper() != "NAN"
            }

        data_ds_ids = sorted(
            _col_ds_ids(master_df, "ds_id")
            | _col_ds_ids(biz_df, "DS_Division_ID")
            | _col_ds_ids(poi_df, "DS_Division_ID")
        )
        boundary_ds_ids = sorted(
            _col_ds_ids(gn_gdf, "DS_Division_ID")
            | _col_ds_ids(ds_gdf, "DS_Division_ID")
        )

        all_run_ds_ids: Dict[str, List[str]] = {}
        if master_df is not None and not master_df.empty and "pipeline_run_id" in master_df.columns:
            for rid, grp in master_df.dropna(subset=["pipeline_run_id", "ds_id"]).groupby("pipeline_run_id"):
                all_run_ds_ids[str(rid).strip()] = sorted(
                    {str(x).strip().upper() for x in grp["ds_id"].tolist() if str(x).strip()}
                )

        for ds_id in data_ds_ids:
            gn_ds = gn_gdf[gn_gdf["DS_Division_ID"] == ds_id] if (gn_gdf is not None and not gn_gdf.empty) else None
            ds_row_gdf = ds_gdf[ds_gdf["DS_Division_ID"] == ds_id] if (ds_gdf is not None and not ds_gdf.empty) else None
            master_ds = master_df[master_df["ds_id"] == ds_id] if (master_df is not None and not master_df.empty) else None
            biz_ds = biz_df[biz_df["DS_Division_ID"] == ds_id] if (biz_df is not None and not biz_df.empty) else None
            poi_ds = poi_df[poi_df["DS_Division_ID"] == ds_id] if (poi_df is not None and not poi_df.empty) else None

            ds_res = self._publish_single_ds(
                ds_id=ds_id,
                gn_ds=gn_ds,
                ds_row_gdf=ds_row_gdf,
                master_ds=master_ds,
                biz_ds=biz_ds,
                poi_ds=poi_ds,
                all_run_ds_ids=all_run_ds_ids,
                if_exists=if_exists,
            )
            for k, v in ds_res.items():
                results[k] = results.get(k, False) or v

        extra_boundary_ds_ids = sorted(set(boundary_ds_ids) - set(data_ds_ids))
        if extra_boundary_ds_ids:
            gn_extra = gn_gdf[gn_gdf["DS_Division_ID"].isin(extra_boundary_ds_ids)] if (gn_gdf is not None and not gn_gdf.empty) else None
            ds_extra = ds_gdf[ds_gdf["DS_Division_ID"].isin(extra_boundary_ds_ids)] if (ds_gdf is not None and not ds_gdf.empty) else None
            admin_ds_extra = prepare_admin_ds_df(gn_gdf=gn_extra, ds_gdf=ds_extra)
            admin_gn_extra = prepare_admin_gn_df(gn_gdf=gn_extra)
            with self.engine.begin() as conn:
                if not admin_ds_extra.empty:
                    results["admin_ds_divisions"] = self._sync_admin_ds(conn, admin_ds_extra) or results.get("admin_ds_divisions", False)
                if not admin_gn_extra.empty:
                    results["admin_gn_boundaries"] = self._sync_admin_gn(conn, admin_gn_extra) or results.get("admin_gn_boundaries", False)

        self._log(f"[OK] Normalized database sync complete: {results}")
        return results
