"""
Normalized Database Schema & DataFrame Preparation Module

Defines the normalized PostgreSQL + PostGIS (and SQLite-compatible) schema
for the Tourism SME & Spatial Data Pipeline while preserving the DSS model's
gn_division_master table structure (without ds_population_density and
ds_poverty_headcount_index).
"""

import json
from typing import Any, Dict, List, Optional, Tuple
import pandas as pd
import geopandas as gpd
from sqlalchemy import inspect, text


LEGACY_REMOVED_COLUMNS = ("ds_population_density", "ds_poverty_headcount_index")

POI_GROUPS = ("Coastal_Asset", "Nature_Asset", "Cultural_Attraction", "Tourism_Activity")
BUSINESS_CATEGORIES = (
    "Accommodation",
    "Food_Beverage",
    "Wellness",
    "Retail_Handicrafts",
    "Activity_Tour",
)

GN_MASTER_COLUMNS: List[str] = [
    "pipeline_run_id",
    "ds_id",
    "gn_id",
    "gn_name",
    "destination_type",
    "gn_area_km2",
    "gn_point_on_surface_lat",
    "gn_point_on_surface_lon",
    "distance_to_bus_station_m",
    "distance_to_main_road_m",
    "distance_to_railway_station_m",
    "industrial_presence_flag",
    "source_name",
    "data_collection_date",
    "data_quality_flag",
    *[
        col
        for cat in BUSINESS_CATEGORIES
        for col in (f"business_count_{cat}", f"business_density_{cat}")
    ],
    *[
        col
        for grp in (*POI_GROUPS, "Transport_Access")
        for col in (
            f"distance_to_nearest_{grp}_m",
            f"count_{grp}_within_2km",
            f"count_{grp}_within_5km",
        )
    ],
]

# Reverse dependency order for clean schema drops
NORMALIZED_TABLES_DROP_ORDER = (
    "poi_gn_intersections",
    "ds_poi_attractions",
    "data_licenses",
    "sme_business_categories",
    "sme_businesses",
    "sme_business_records",
    "gn_division_master",
    "pipeline_runs",
    "admin_gn_boundaries",
    "admin_ds_divisions",
)


def _qualify(table_name: str, schema_name: Optional[str]) -> str:
    return f'"{schema_name}"."{table_name}"' if schema_name else f'"{table_name}"'


def _log(logger: Optional[Any], msg: str, level: str = "info") -> None:
    if logger:
        getattr(logger, level)(msg)
    else:
        print(f"[{level.upper()}] {msg}")


def _build_ddl_statements(is_postgres: bool, schema_name: Optional[str]) -> List[str]:
    q = lambda tbl: _qualify(tbl, schema_name)
    geom_col = ",\n    geometry geometry(GEOMETRY, 4326)" if is_postgres else ""
    point_col = ",\n    geometry geometry(POINT, 4326)" if is_postgres else ""
    json_type = "JSONB" if is_postgres else "TEXT"
    ts_type = "TIMESTAMPTZ" if is_postgres else "TEXT"

    stmts = [
        f"""
        CREATE TABLE IF NOT EXISTS {q('admin_ds_divisions')} (
            ds_id TEXT PRIMARY KEY,
            ds_name TEXT,
            district_name TEXT,
            destination_type TEXT,
            boundary_source TEXT,
            boundary_version_date TEXT{geom_col}
        );
        """,
        f"""
        CREATE TABLE IF NOT EXISTS {q('admin_gn_boundaries')} (
            gn_id TEXT PRIMARY KEY,
            ds_id TEXT NOT NULL REFERENCES {q('admin_ds_divisions')}(ds_id),
            gn_name TEXT,
            gn_point_on_surface_lat DOUBLE PRECISION,
            gn_point_on_surface_lon DOUBLE PRECISION,
            boundary_source TEXT,
            boundary_version_date TEXT{geom_col}
        );
        """,
        f"""
        CREATE TABLE IF NOT EXISTS {q('pipeline_runs')} (
            pipeline_run_id TEXT PRIMARY KEY,
            source_name TEXT,
            data_collection_date {ts_type},
            ds_ids {json_type}
        );
        """,
        f"""
        CREATE TABLE IF NOT EXISTS {q('data_licenses')} (
            license_code TEXT PRIMARY KEY,
            attribution_text TEXT NOT NULL
        );
        """,
        f"""
        CREATE TABLE IF NOT EXISTS {q('gn_division_master')} (
            pipeline_run_id TEXT REFERENCES {q('pipeline_runs')}(pipeline_run_id),
            ds_id TEXT NOT NULL REFERENCES {q('admin_ds_divisions')}(ds_id),
            gn_id TEXT PRIMARY KEY REFERENCES {q('admin_gn_boundaries')}(gn_id),
            gn_name TEXT,
            destination_type TEXT,
            gn_area_km2 DOUBLE PRECISION,
            gn_point_on_surface_lat DOUBLE PRECISION,
            gn_point_on_surface_lon DOUBLE PRECISION,
            distance_to_bus_station_m DOUBLE PRECISION,
            distance_to_main_road_m DOUBLE PRECISION,
            distance_to_railway_station_m DOUBLE PRECISION,
            industrial_presence_flag BOOLEAN,
            source_name TEXT,
            data_collection_date {ts_type},
            data_quality_flag TEXT,
            "business_count_Accommodation" BIGINT,
            "business_density_Accommodation" DOUBLE PRECISION,
            "business_count_Food_Beverage" BIGINT,
            "business_density_Food_Beverage" DOUBLE PRECISION,
            "business_count_Wellness" BIGINT,
            "business_density_Wellness" DOUBLE PRECISION,
            "business_count_Retail_Handicrafts" BIGINT,
            "business_density_Retail_Handicrafts" DOUBLE PRECISION,
            "business_count_Activity_Tour" BIGINT,
            "business_density_Activity_Tour" DOUBLE PRECISION,
            "distance_to_nearest_Coastal_Asset_m" DOUBLE PRECISION,
            "count_Coastal_Asset_within_2km" BIGINT,
            "count_Coastal_Asset_within_5km" BIGINT,
            "distance_to_nearest_Nature_Asset_m" DOUBLE PRECISION,
            "count_Nature_Asset_within_2km" BIGINT,
            "count_Nature_Asset_within_5km" BIGINT,
            "distance_to_nearest_Cultural_Attraction_m" DOUBLE PRECISION,
            "count_Cultural_Attraction_within_2km" BIGINT,
            "count_Cultural_Attraction_within_5km" BIGINT,
            "distance_to_nearest_Tourism_Activity_m" DOUBLE PRECISION,
            "count_Tourism_Activity_within_2km" BIGINT,
            "count_Tourism_Activity_within_5km" BIGINT,
            "distance_to_nearest_Transport_Access_m" DOUBLE PRECISION,
            "count_Transport_Access_within_2km" BIGINT,
            "count_Transport_Access_within_5km" BIGINT
        );
        """,
        f"""
        CREATE TABLE IF NOT EXISTS {q('sme_businesses')} (
            business_id TEXT PRIMARY KEY,
            pipeline_run_id TEXT REFERENCES {q('pipeline_runs')}(pipeline_run_id),
            business_name TEXT,
            gps_latitude DOUBLE PRECISION,
            gps_longitude DOUBLE PRECISION,
            gn_id TEXT REFERENCES {q('admin_gn_boundaries')}(gn_id),
            ds_id TEXT NOT NULL REFERENCES {q('admin_ds_divisions')}(ds_id),
            assignment_method TEXT,
            google_rating DOUBLE PRECISION,
            review_count INTEGER,
            business_status TEXT,
            data_collection_at {ts_type},
            data_source TEXT{point_col}
        );
        """,
        f"""
        CREATE TABLE IF NOT EXISTS {q('sme_business_categories')} (
            business_id TEXT NOT NULL REFERENCES {q('sme_businesses')}(business_id) ON DELETE CASCADE,
            business_category TEXT NOT NULL,
            ds_id TEXT NOT NULL REFERENCES {q('admin_ds_divisions')}(ds_id),
            PRIMARY KEY (business_id, business_category)
        );
        """,
        f"""
        CREATE TABLE IF NOT EXISTS {q('ds_poi_attractions')} (
            osm_uid TEXT PRIMARY KEY,
            pipeline_run_id TEXT REFERENCES {q('pipeline_runs')}(pipeline_run_id),
            osm_element_type TEXT,
            osm_element_id BIGINT,
            poi_name TEXT,
            poi_group TEXT,
            poi_subtype TEXT,
            poi_point_on_surface_lat DOUBLE PRECISION,
            poi_point_on_surface_lon DOUBLE PRECISION,
            poi_area_km2 DOUBLE PRECISION,
            geometry_type TEXT,
            primary_gn_id TEXT REFERENCES {q('admin_gn_boundaries')}(gn_id),
            ds_id TEXT NOT NULL REFERENCES {q('admin_ds_divisions')}(ds_id),
            raw_osm_tags {json_type},
            osm_extraction_at {ts_type},
            license_code TEXT REFERENCES {q('data_licenses')}(license_code){point_col}
        );
        """,
        f"""
        CREATE TABLE IF NOT EXISTS {q('poi_gn_intersections')} (
            osm_uid TEXT NOT NULL REFERENCES {q('ds_poi_attractions')}(osm_uid) ON DELETE CASCADE,
            gn_id TEXT NOT NULL REFERENCES {q('admin_gn_boundaries')}(gn_id),
            ds_id TEXT NOT NULL REFERENCES {q('admin_ds_divisions')}(ds_id),
            PRIMARY KEY (osm_uid, gn_id)
        );
        """,
    ]

    if not is_postgres:
        # Mirror contract table in SQLite test DBs (PostgreSQL manages it via supabase_batch_contract.sql)
        stmts.append(
            f"""
            CREATE TABLE IF NOT EXISTS {q('dss_published_batches')} (
                ds_id TEXT PRIMARY KEY REFERENCES {q('admin_ds_divisions')}(ds_id),
                pipeline_run_id TEXT NOT NULL REFERENCES {q('pipeline_runs')}(pipeline_run_id),
                published_at TEXT NOT NULL,
                gn_rows BIGINT NOT NULL CHECK (gn_rows > 0),
                business_rows BIGINT NOT NULL CHECK (business_rows >= 0),
                category_rows BIGINT NOT NULL CHECK (category_rows >= 0),
                poi_rows BIGINT NOT NULL CHECK (poi_rows >= 0),
                intersection_rows BIGINT NOT NULL CHECK (intersection_rows >= 0)
            );
            """
        )

    # B-tree indexes for DS/GN filtering, joins, and upsert deletes
    btree_indexes = [
        ("idx_admin_gn_boundaries_ds_id", "admin_gn_boundaries", "ds_id"),
        ("idx_gn_division_master_ds_id", "gn_division_master", "ds_id"),
        ("idx_gn_division_master_run_id", "gn_division_master", "pipeline_run_id"),
        ("idx_gn_division_master_dest_type", "gn_division_master", "destination_type"),
        ("idx_sme_businesses_ds_id", "sme_businesses", "ds_id"),
        ("idx_sme_businesses_gn_id", "sme_businesses", "gn_id"),
        ("idx_sme_businesses_run_id", "sme_businesses", "pipeline_run_id"),
        ("idx_sme_business_categories_cat", "sme_business_categories", "business_category"),
        ("idx_sme_business_categories_ds_id", "sme_business_categories", "ds_id"),
        ("idx_ds_poi_attractions_ds_id", "ds_poi_attractions", "ds_id"),
        ("idx_ds_poi_attractions_primary_gn_id", "ds_poi_attractions", "primary_gn_id"),
        ("idx_ds_poi_attractions_run_id", "ds_poi_attractions", "pipeline_run_id"),
        ("idx_ds_poi_attractions_group_subtype", "ds_poi_attractions", "poi_group, poi_subtype"),
        ("idx_poi_gn_intersections_gn_id", "poi_gn_intersections", "gn_id"),
        ("idx_poi_gn_intersections_ds_id", "poi_gn_intersections", "ds_id"),
    ]
    for idx_name, tbl_name, cols in btree_indexes:
        stmts.append(f"CREATE INDEX IF NOT EXISTS {idx_name} ON {q(tbl_name)} ({cols});")

    if is_postgres:
        for tbl in ("admin_ds_divisions", "admin_gn_boundaries", "sme_businesses", "ds_poi_attractions"):
            stmts.append(
                f"CREATE INDEX IF NOT EXISTS idx_{tbl}_geom ON {q(tbl)} USING GIST (geometry);"
            )
        stmts.append(
            f"CREATE INDEX IF NOT EXISTS idx_ds_poi_attractions_tags ON {q('ds_poi_attractions')} USING GIN (raw_osm_tags);"
        )

    # Compatibility views joining normalized tables (drop & recreate to allow schema evolution)
    stmts.append(f"DROP VIEW IF EXISTS {q('v_sme_business_records')};")
    stmts.append(
        f"""
        CREATE VIEW {q('v_sme_business_records')} AS
        SELECT
            b.business_id,
            b.business_name,
            c.business_category,
            b.gps_latitude,
            b.gps_longitude,
            b.gn_id,
            b.ds_id,
            b.assignment_method,
            b.google_rating,
            b.review_count,
            b.business_status,
            b.data_collection_at,
            b.data_source
            {', b.geometry' if is_postgres else ''},
            b.pipeline_run_id
        FROM {q('sme_businesses')} b
        JOIN {q('sme_business_categories')} c ON b.business_id = c.business_id;
        """
    )
    stmts.append(f"DROP VIEW IF EXISTS {q('v_ds_poi_attractions')};")
    stmts.append(
        f"""
        CREATE VIEW {q('v_ds_poi_attractions')} AS
        SELECT
            p.*,
            l.attribution_text
        FROM {q('ds_poi_attractions')} p
        LEFT JOIN {q('data_licenses')} l ON p.license_code = l.license_code;
        """
    )

    return stmts


def _check_legacy_unnormalized_tables(engine: Any, schema_name: Optional[str]) -> List[str]:
    inspector = inspect(engine)
    legacy = []
    for tbl in ("admin_gn_boundaries", "ds_poi_attractions"):
        if inspector.has_table(tbl, schema=schema_name):
            cols = {c["name"] for c in inspector.get_columns(tbl, schema=schema_name)}
            if "ds_id" not in cols:
                legacy.append(tbl)
    return legacy


def reset_normalized_schema(engine: Any, logger: Optional[Any] = None) -> None:
    """Drops existing normalized or legacy pipeline tables/views and recreates the normalized schema."""
    is_postgres = engine.dialect.name == "postgresql"
    schema_name = "public" if is_postgres else None
    q = lambda tbl: _qualify(tbl, schema_name)
    cascade = " CASCADE" if is_postgres else ""

    inspector = inspect(engine)
    existing_views = set(inspector.get_view_names(schema=schema_name))
    existing_tables = set(inspector.get_table_names(schema=schema_name))

    with engine.begin() as conn:
        for view_name in ("v_sme_business_records", "v_ds_poi_attractions", "sme_business_records"):
            if view_name in existing_views:
                conn.execute(text(f"DROP VIEW IF EXISTS {q(view_name)}{cascade};"))
        for tbl_name in NORMALIZED_TABLES_DROP_ORDER:
            if tbl_name in existing_tables:
                conn.execute(text(f"DROP TABLE IF EXISTS {q(tbl_name)}{cascade};"))

    _log(logger, "Dropped existing pipeline tables for clean normalized schema creation.")
    ensure_normalized_schema(engine, logger=logger)


def ensure_normalized_schema(engine: Any, logger: Optional[Any] = None) -> None:
    """
    Ensures the normalized tables, constraints, indexes, and views exist.
    Drops deprecated ds_population_density / ds_poverty_headcount_index columns
    from gn_division_master if found.
    """
    is_postgres = engine.dialect.name == "postgresql"
    schema_name = "public" if is_postgres else None

    legacy_tables = _check_legacy_unnormalized_tables(engine, schema_name)
    if legacy_tables:
        raise RuntimeError(
            f"Legacy unnormalized schema detected on table(s) {legacy_tables}. "
            "Run with reset_schema=True (or `sync-db --reset-schema`) to recreate normalized tables."
        )

    inspector = inspect(engine)
    if inspector.has_table("gn_division_master", schema=schema_name):
        existing_cols = {c["name"] for c in inspector.get_columns("gn_division_master", schema=schema_name)}
        cols_to_drop = [c for c in LEGACY_REMOVED_COLUMNS if c in existing_cols]
        if cols_to_drop:
            q_master = _qualify("gn_division_master", schema_name)
            with engine.begin() as conn:
                for col in cols_to_drop:
                    if is_postgres:
                        conn.execute(text(f'ALTER TABLE {q_master} DROP COLUMN IF EXISTS "{col}";'))
                    else:
                        conn.execute(text(f'ALTER TABLE {q_master} DROP COLUMN "{col}";'))
            _log(logger, f"Dropped deprecated column(s) {cols_to_drop} from gn_division_master.")

    stmts = _build_ddl_statements(is_postgres=is_postgres, schema_name=schema_name)
    json_type = "JSONB" if is_postgres else "TEXT"
    add_columns_if_missing = [
        ("pipeline_runs", "ds_ids", json_type),
        ("sme_businesses", "pipeline_run_id", f"TEXT REFERENCES {_qualify('pipeline_runs', schema_name)}(pipeline_run_id)"),
        ("ds_poi_attractions", "pipeline_run_id", f"TEXT REFERENCES {_qualify('pipeline_runs', schema_name)}(pipeline_run_id)"),
    ]
    with engine.begin() as conn:
        # Upgrade existing normalized tables in place before creating indexes/views
        for tbl_name, col_name, col_def in add_columns_if_missing:
            if inspector.has_table(tbl_name, schema=schema_name):
                tbl_cols = {c["name"] for c in inspector.get_columns(tbl_name, schema=schema_name)}
                if col_name not in tbl_cols:
                    q_tbl = _qualify(tbl_name, schema_name)
                    conn.execute(text(f'ALTER TABLE {q_tbl} ADD COLUMN "{col_name}" {col_def};'))
                    _log(logger, f"Added '{col_name}' column to '{tbl_name}'.")

        for stmt in stmts:
            conn.execute(text(stmt))

    _log(logger, "Verified normalized database schema, keys, and indexes.")


def verify_dss_batch_contract(engine: Any, logger: Optional[Any] = None) -> None:
    """
    Verifies that public.dss_published_batches and public.publish_dss_batch(text, text)
    exist and that the current database role has the required privileges.
    """
    if engine.dialect.name != "postgresql":
        return

    with engine.connect() as conn:
        tbl = conn.execute(text("SELECT to_regclass('public.dss_published_batches')")).scalar()
        if not tbl:
            raise RuntimeError(
                "Missing required contract table 'public.dss_published_batches'. "
                "Apply supabase_batch_contract.sql before publishing."
            )

        fn_row = conn.execute(
            text(
                "SELECT p.prosecdef FROM pg_proc p "
                "JOIN pg_namespace n ON n.oid = p.pronamespace "
                "WHERE n.nspname = 'public' AND p.proname = 'publish_dss_batch' "
                "AND pg_get_function_identity_arguments(p.oid) = 'target_ds text, target_run text'"
            )
        ).fetchone()
        if not fn_row:
            raise RuntimeError(
                "Missing required contract function 'public.publish_dss_batch(text, text)'. "
                "Apply supabase_batch_contract.sql before publishing."
            )

        has_exec = conn.execute(
            text("SELECT has_function_privilege(current_user, 'public.publish_dss_batch(text, text)', 'EXECUTE')")
        ).scalar()
        if not has_exec:
            raise RuntimeError(
                "Current database role lacks EXECUTE privilege on 'public.publish_dss_batch(text, text)'."
            )

        # Since publish_dss_batch is SECURITY INVOKER unless altered, verify table privileges too
        if not fn_row[0]:
            privs = conn.execute(
                text(
                    "SELECT has_table_privilege(current_user, 'public.dss_published_batches', 'SELECT'), "
                    "has_table_privilege(current_user, 'public.dss_published_batches', 'INSERT'), "
                    "has_table_privilege(current_user, 'public.dss_published_batches', 'UPDATE')"
                )
            ).fetchone()
            if not privs or not all(privs):
                raise RuntimeError(
                    "Current database role lacks SELECT/INSERT/UPDATE privileges on 'public.dss_published_batches' "
                    "required by SECURITY INVOKER publish_dss_batch."
                )

    _log(logger, "Verified DSS batch contract objects (dss_published_batches, publish_dss_batch) and privileges.")


def _clean_str(val: Any) -> Optional[str]:
    if val is None or pd.isna(val):
        return None
    s = str(val).strip()
    return s if s else None


def _parse_json_list(val: Any) -> List[str]:
    if isinstance(val, list):
        return [str(x).strip() for x in val if str(x).strip()]
    if val is None or pd.isna(val):
        return []
    try:
        parsed = json.loads(str(val))
        if isinstance(parsed, list):
            return [str(x).strip() for x in parsed if str(x).strip()]
    except Exception:
        pass
    return []


def prepare_admin_ds_df(
    gn_gdf: Optional[gpd.GeoDataFrame] = None,
    ds_gdf: Optional[gpd.GeoDataFrame] = None,
    master_df: Optional[pd.DataFrame] = None,
    biz_df: Optional[pd.DataFrame] = None,
    poi_df: Optional[pd.DataFrame] = None,
) -> pd.DataFrame:
    """Builds normalized rows for admin_ds_divisions from boundary GeoDataFrames and/or CSV datasets."""
    records: Dict[str, Dict[str, Any]] = {}

    def _ensure_rec(ds_id: str) -> Dict[str, Any]:
        if ds_id not in records:
            records[ds_id] = {
                "ds_id": ds_id,
                "ds_name": None,
                "district_name": None,
                "destination_type": None,
                "boundary_source": None,
                "boundary_version_date": None,
                "geom_wkt": None,
            }
        return records[ds_id]

    if ds_gdf is not None and not ds_gdf.empty:
        ds_proj = ds_gdf.to_crs("EPSG:4326") if (ds_gdf.crs is not None and ds_gdf.crs.to_epsg() != 4326) else ds_gdf
        for _, row in ds_proj.iterrows():
            ds_id = _clean_str(row.get("DS_Division_ID"))
            if not ds_id:
                continue
            rec = _ensure_rec(ds_id)
            rec["ds_name"] = _clean_str(row.get("DS_Division_Name")) or rec["ds_name"]
            rec["district_name"] = _clean_str(row.get("District_Name")) or rec["district_name"]
            rec["boundary_source"] = _clean_str(row.get("Boundary_Source")) or rec["boundary_source"]
            rec["boundary_version_date"] = _clean_str(row.get("Boundary_Version_Date")) or rec["boundary_version_date"]
            geom = row.get("geometry")
            if geom is not None and not geom.is_empty:
                rec["geom_wkt"] = geom.wkt

    if gn_gdf is not None and not gn_gdf.empty:
        gn_proj = gn_gdf.to_crs("EPSG:4326") if (gn_gdf.crs is not None and gn_gdf.crs.to_epsg() != 4326) else gn_gdf
        for ds_id_raw, group in gn_proj.groupby("DS_Division_ID", dropna=True):
            ds_id = _clean_str(ds_id_raw)
            if not ds_id:
                continue
            rec = _ensure_rec(ds_id)
            if rec["ds_name"] is None and "DS_Division_Name" in group.columns:
                vals = group["DS_Division_Name"].dropna()
                if not vals.empty:
                    rec["ds_name"] = _clean_str(vals.iloc[0])
            if rec["district_name"] is None and "District_Name" in group.columns:
                vals = group["District_Name"].dropna()
                if not vals.empty:
                    rec["district_name"] = _clean_str(vals.iloc[0])
            if rec["boundary_source"] is None and "Boundary_Source" in group.columns:
                vals = group["Boundary_Source"].dropna()
                if not vals.empty:
                    rec["boundary_source"] = _clean_str(vals.iloc[0])
            if rec["boundary_version_date"] is None and "Boundary_Version_Date" in group.columns:
                vals = group["Boundary_Version_Date"].dropna()
                if not vals.empty:
                    rec["boundary_version_date"] = _clean_str(vals.iloc[0])
            if rec["geom_wkt"] is None and "geometry" in group.columns:
                valid_geoms = group["geometry"].dropna()
                if not valid_geoms.empty:
                    rec["geom_wkt"] = valid_geoms.union_all().wkt

    if master_df is not None and not master_df.empty and "ds_id" in master_df.columns:
        for _, row in master_df[["ds_id", *(["destination_type"] if "destination_type" in master_df.columns else [])]].drop_duplicates().iterrows():
            ds_id = _clean_str(row.get("ds_id"))
            if not ds_id:
                continue
            rec = _ensure_rec(ds_id)
            dest = _clean_str(row.get("destination_type"))
            if dest and dest != "Unknown":
                rec["destination_type"] = dest
            elif rec["destination_type"] is None and dest:
                rec["destination_type"] = dest

    for df, col in ((biz_df, "DS_Division_ID"), (poi_df, "DS_Division_ID")):
        if df is not None and not df.empty and col in df.columns:
            for val in df[col].dropna().unique():
                ds_id = _clean_str(val)
                if ds_id:
                    _ensure_rec(ds_id)

    return pd.DataFrame(list(records.values()))


def prepare_admin_gn_df(
    gn_gdf: Optional[gpd.GeoDataFrame] = None,
    master_df: Optional[pd.DataFrame] = None,
    biz_df: Optional[pd.DataFrame] = None,
    poi_df: Optional[pd.DataFrame] = None,
) -> pd.DataFrame:
    """Builds normalized rows for admin_gn_boundaries, including stubs for orphan CSV references."""
    records: Dict[str, Dict[str, Any]] = {}

    def _ensure_rec(gn_id: str, ds_id: str) -> Dict[str, Any]:
        if gn_id not in records:
            records[gn_id] = {
                "gn_id": gn_id,
                "ds_id": ds_id,
                "gn_name": None,
                "gn_point_on_surface_lat": None,
                "gn_point_on_surface_lon": None,
                "boundary_source": None,
                "boundary_version_date": None,
                "geom_wkt": None,
            }
        return records[gn_id]

    if gn_gdf is not None and not gn_gdf.empty:
        gn_proj = gn_gdf.to_crs("EPSG:4326") if (gn_gdf.crs is not None and gn_gdf.crs.to_epsg() != 4326) else gn_gdf
        for _, row in gn_proj.iterrows():
            gn_id = _clean_str(row.get("GN_Division_ID"))
            ds_id = _clean_str(row.get("DS_Division_ID"))
            if not gn_id or not ds_id:
                continue
            rec = _ensure_rec(gn_id, ds_id)
            rec["gn_name"] = _clean_str(row.get("GN_Division_Name"))
            lat = row.get("GN_PointOnSurface_Lat")
            lon = row.get("GN_PointOnSurface_Lon")
            rec["gn_point_on_surface_lat"] = None if pd.isna(lat) else float(lat)
            rec["gn_point_on_surface_lon"] = None if pd.isna(lon) else float(lon)
            rec["boundary_source"] = _clean_str(row.get("Boundary_Source"))
            rec["boundary_version_date"] = _clean_str(row.get("Boundary_Version_Date"))
            geom = row.get("geometry")
            if geom is not None and not geom.is_empty:
                rec["geom_wkt"] = geom.wkt

    if master_df is not None and not master_df.empty:
        for _, row in master_df.iterrows():
            gn_id = _clean_str(row.get("gn_id"))
            ds_id = _clean_str(row.get("ds_id"))
            if gn_id and ds_id:
                rec = _ensure_rec(gn_id, ds_id)
                if rec["gn_name"] is None:
                    rec["gn_name"] = _clean_str(row.get("gn_name"))
                if rec["gn_point_on_surface_lat"] is None and not pd.isna(row.get("gn_point_on_surface_lat")):
                    rec["gn_point_on_surface_lat"] = float(row.get("gn_point_on_surface_lat"))
                if rec["gn_point_on_surface_lon"] is None and not pd.isna(row.get("gn_point_on_surface_lon")):
                    rec["gn_point_on_surface_lon"] = float(row.get("gn_point_on_surface_lon"))

    if biz_df is not None and not biz_df.empty:
        for _, row in biz_df.iterrows():
            gn_id = _clean_str(row.get("GN_Division_ID"))
            ds_id = _clean_str(row.get("DS_Division_ID"))
            if gn_id and ds_id:
                _ensure_rec(gn_id, ds_id)

    if poi_df is not None and not poi_df.empty:
        for _, row in poi_df.iterrows():
            ds_id = _clean_str(row.get("DS_Division_ID"))
            if not ds_id:
                continue
            p_gn = _clean_str(row.get("Primary_GN_Division_ID"))
            if p_gn:
                _ensure_rec(p_gn, ds_id)
            for i_gn in _parse_json_list(row.get("Intersecting_GN_Divisions_JSON")):
                _ensure_rec(i_gn, ds_id)

    return pd.DataFrame(list(records.values()))


def prepare_pipeline_runs_df(
    master_df: Optional[pd.DataFrame],
    ds_ids: Optional[List[str]] = None,
) -> pd.DataFrame:
    """Extracts unique pipeline run metadata for pipeline_runs."""
    if master_df is None or master_df.empty or "pipeline_run_id" not in master_df.columns:
        return pd.DataFrame(columns=["pipeline_run_id", "source_name", "data_collection_date", "ds_ids"])
    cols = [c for c in ("pipeline_run_id", "source_name", "data_collection_date") if c in master_df.columns]
    runs = master_df[cols].dropna(subset=["pipeline_run_id"]).drop_duplicates(subset=["pipeline_run_id"]).copy()
    for missing in ("source_name", "data_collection_date"):
        if missing not in runs.columns:
            runs[missing] = None
    if ds_ids is not None:
        runs["ds_ids"] = json.dumps(sorted(set(ds_ids)))
    elif "ds_id" in master_df.columns:
        run_ds_map = (
            master_df.dropna(subset=["pipeline_run_id", "ds_id"])
            .groupby("pipeline_run_id")["ds_id"]
            .apply(lambda s: json.dumps(sorted(set(str(x).strip() for x in s))))
            .to_dict()
        )
        runs["ds_ids"] = runs["pipeline_run_id"].map(run_ds_map)
    else:
        runs["ds_ids"] = None
    return runs[["pipeline_run_id", "source_name", "data_collection_date", "ds_ids"]]


def prepare_gn_master_df(master_df: pd.DataFrame) -> pd.DataFrame:
    """
    Preserves gn_division_master columns for the DSS model while removing
    ds_population_density and ds_poverty_headcount_index.
    """
    if master_df.empty:
        return pd.DataFrame(columns=GN_MASTER_COLUMNS)
    df = master_df.drop(columns=list(LEGACY_REMOVED_COLUMNS), errors="ignore").copy()
    for col in GN_MASTER_COLUMNS:
        if col not in df.columns:
            df[col] = None
    return df[GN_MASTER_COLUMNS]


def prepare_sme_business_dfs(
    biz_df: pd.DataFrame,
    pipeline_run_id: Optional[str] = None,
) -> Tuple[pd.DataFrame, pd.DataFrame]:
    """Splits flat business records into normalized sme_businesses and sme_business_categories."""
    if biz_df.empty:
        return pd.DataFrame(), pd.DataFrame()

    df = biz_df.copy()
    lat_col = "GPS_Latitude" if "GPS_Latitude" in df.columns else "Latitude"
    lon_col = "GPS_Longitude" if "GPS_Longitude" in df.columns else "Longitude"

    biz_norm = pd.DataFrame({
        "business_id": df["Business_ID"].map(_clean_str),
        "pipeline_run_id": pipeline_run_id,
        "business_name": df["Business_Name"].map(_clean_str) if "Business_Name" in df.columns else None,
        "gps_latitude": pd.to_numeric(df[lat_col], errors="coerce") if lat_col in df.columns else None,
        "gps_longitude": pd.to_numeric(df[lon_col], errors="coerce") if lon_col in df.columns else None,
        "gn_id": df["GN_Division_ID"].map(_clean_str) if "GN_Division_ID" in df.columns else None,
        "ds_id": df["DS_Division_ID"].map(_clean_str) if "DS_Division_ID" in df.columns else None,
        "assignment_method": df["Assignment_Method"].map(_clean_str) if "Assignment_Method" in df.columns else None,
        "google_rating": pd.to_numeric(df["Google_Rating"], errors="coerce") if "Google_Rating" in df.columns else None,
        "review_count": pd.to_numeric(df["Review_Count"], errors="coerce").astype("Int64") if "Review_Count" in df.columns else None,
        "business_status": df["Business_Status"].map(_clean_str) if "Business_Status" in df.columns else None,
        "data_collection_at": df["Data_Collection_At"].map(_clean_str) if "Data_Collection_At" in df.columns else None,
        "data_source": df["Data_Source"].map(_clean_str) if "Data_Source" in df.columns else None,
    }).dropna(subset=["business_id", "ds_id"])

    businesses_df = biz_norm.drop_duplicates(subset=["business_id"], keep="first").reset_index(drop=True)

    if "Business_Category" in df.columns:
        ds_map = dict(zip(businesses_df["business_id"], businesses_df["ds_id"]))
        cats_df = pd.DataFrame({
            "business_id": df["Business_ID"].map(_clean_str),
            "business_category": df["Business_Category"].map(_clean_str),
        }).dropna(subset=["business_id", "business_category"])
        cats_df["ds_id"] = cats_df["business_id"].map(ds_map)
        cats_df = cats_df.dropna(subset=["ds_id"]).drop_duplicates(subset=["business_id", "business_category"]).reset_index(drop=True)
    else:
        cats_df = pd.DataFrame(columns=["business_id", "business_category", "ds_id"])

    return businesses_df, cats_df


def prepare_poi_dfs(
    poi_df: pd.DataFrame,
    pipeline_run_id: Optional[str] = None,
) -> Tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """Splits flat POI master records into data_licenses, ds_poi_attractions, and poi_gn_intersections."""
    if poi_df.empty:
        return pd.DataFrame(), pd.DataFrame(), pd.DataFrame()

    df = poi_df.copy()
    lat_col = "POI_PointOnSurface_Lat" if "POI_PointOnSurface_Lat" in df.columns else "Latitude"
    lon_col = "POI_PointOnSurface_Lon" if "POI_PointOnSurface_Lon" in df.columns else "Longitude"

    licenses_df = pd.DataFrame(columns=["license_code", "attribution_text"])
    if "OSM_Data_License" in df.columns:
        licenses_df = pd.DataFrame({
            "license_code": df["OSM_Data_License"].map(_clean_str),
            "attribution_text": df["Attribution_Text"].map(_clean_str) if "Attribution_Text" in df.columns else "",
        }).dropna(subset=["license_code"])
        licenses_df["attribution_text"] = licenses_df["attribution_text"].fillna("")
        licenses_df = licenses_df.drop_duplicates(subset=["license_code"]).reset_index(drop=True)

    pois_norm = pd.DataFrame({
        "osm_uid": df["OSM_UID"].map(_clean_str),
        "pipeline_run_id": pipeline_run_id,
        "osm_element_type": df["OSM_Element_Type"].map(_clean_str) if "OSM_Element_Type" in df.columns else None,
        "osm_element_id": pd.to_numeric(df["OSM_Element_ID"], errors="coerce").astype("Int64") if "OSM_Element_ID" in df.columns else None,
        "poi_name": df["POI_Name"].map(_clean_str) if "POI_Name" in df.columns else None,
        "poi_group": df["POI_Group"].map(_clean_str) if "POI_Group" in df.columns else None,
        "poi_subtype": df["POI_Subtype"].map(_clean_str) if "POI_Subtype" in df.columns else None,
        "poi_point_on_surface_lat": pd.to_numeric(df[lat_col], errors="coerce") if lat_col in df.columns else None,
        "poi_point_on_surface_lon": pd.to_numeric(df[lon_col], errors="coerce") if lon_col in df.columns else None,
        "poi_area_km2": pd.to_numeric(df["POI_Area_km2"], errors="coerce") if "POI_Area_km2" in df.columns else None,
        "geometry_type": df["Geometry_Type"].map(_clean_str) if "Geometry_Type" in df.columns else None,
        "primary_gn_id": df["Primary_GN_Division_ID"].map(_clean_str) if "Primary_GN_Division_ID" in df.columns else None,
        "ds_id": df["DS_Division_ID"].map(_clean_str) if "DS_Division_ID" in df.columns else None,
        "raw_osm_tags": df["Raw_OSM_Tags_JSON"].map(_clean_str) if "Raw_OSM_Tags_JSON" in df.columns else None,
        "osm_extraction_at": df["OSM_Extraction_At"].map(_clean_str) if "OSM_Extraction_At" in df.columns else None,
        "license_code": df["OSM_Data_License"].map(_clean_str) if "OSM_Data_License" in df.columns else None,
    }).dropna(subset=["osm_uid", "ds_id"])

    pois_df = pois_norm.drop_duplicates(subset=["osm_uid"], keep="first").reset_index(drop=True)

    uid_to_ds = dict(zip(pois_df["osm_uid"], pois_df["ds_id"]))
    intersections: List[Dict[str, str]] = []
    if "Intersecting_GN_Divisions_JSON" in df.columns:
        for _, row in df.iterrows():
            osm_uid = _clean_str(row.get("OSM_UID"))
            if not osm_uid or osm_uid not in uid_to_ds:
                continue
            ds_id = uid_to_ds[osm_uid]
            for gn_id in _parse_json_list(row.get("Intersecting_GN_Divisions_JSON")):
                intersections.append({"osm_uid": osm_uid, "gn_id": gn_id, "ds_id": ds_id})

    intersections_df = (
        pd.DataFrame(intersections).drop_duplicates(subset=["osm_uid", "gn_id"]).reset_index(drop=True)
        if intersections
        else pd.DataFrame(columns=["osm_uid", "gn_id", "ds_id"])
    )

    return licenses_df, pois_df, intersections_df
