# Supabase Database Schema Overview (Tourism SME & Spatial Data Pipeline)

**Schema:** `public` (PostgreSQL + PostGIS, `EPSG:4326` WGS84)  
**Source definition:** `src/db_schema.py`

---

## 1. Entity Relationship Summary

- **Standard join keys** across all tables:
  - `ds_id` — Divisional Secretariat (DS) Division ID (e.g., `LK3239`)
  - `gn_id` — Grama Niladhari (GN) Division ID (e.g., `LK3239005`)
- **Spatial indexing:** All `geometry` columns use `EPSG:4326` with PostGIS `GIST` indexes.
- **Core tables & views:**
  - `admin_ds_divisions` — DS division metadata & boundary polygons
  - `admin_gn_boundaries` — GN division metadata & boundary polygons (`ds_id` FK)
  - `pipeline_runs` — Pipeline execution audit metadata
  - `gn_division_master` — **Primary DSS model input table** (1 row per GN division)
  - `sme_businesses` + `sme_business_categories` (view: `v_sme_business_records`) — Individual SME businesses
  - `ds_poi_attractions` + `poi_gn_intersections` + `data_licenses` (view: `v_ds_poi_attractions`) — Individual POIs & attractions

---

## 2. Primary DSS Model Input Table: `gn_division_master`

One row per GN division (`gn_id` PK).  
> **Note:** Mixed-case metric columns must be double-quoted in PostgreSQL SQL queries (e.g. `"business_count_Accommodation"`).

| Column | Type | Key / Index | Description |
|---|---|---|---|
| `pipeline_run_id` | `TEXT` | FK → `pipeline_runs(pipeline_run_id)`, B-tree | Pipeline execution ID |
| `ds_id` | `TEXT` | NOT NULL, FK → `admin_ds_divisions(ds_id)`, B-tree | Parent DS division ID |
| `gn_id` | `TEXT` | **PK**, FK → `admin_gn_boundaries(gn_id)` | GN division ID |
| `gn_name` | `TEXT` | — | GN division name |
| `destination_type` | `TEXT` | B-tree | Destination classification (e.g. `Coastal`, `Cultural`) |
| `gn_area_km2` | `DOUBLE PRECISION` | — | GN area in km² (`EPSG:5234`) |
| `gn_point_on_surface_lat` | `DOUBLE PRECISION` | — | Representative point latitude |
| `gn_point_on_surface_lon` | `DOUBLE PRECISION` | — | Representative point longitude |
| `distance_to_bus_station_m` | `DOUBLE PRECISION` | — | Meters to nearest bus station (`NULL` if none) |
| `distance_to_main_road_m` | `DOUBLE PRECISION` | — | Meters to nearest trunk/primary/secondary road |
| `distance_to_railway_station_m` | `DOUBLE PRECISION` | — | Meters to nearest railway station (`NULL` if none) |
| `industrial_presence_flag` | `BOOLEAN` | — | Industrial presence indicator |
| `source_name` | `TEXT` | — | Pipeline source label |
| `data_collection_date` | `TIMESTAMPTZ` | — | Collection timestamp |
| `data_quality_flag` | `TEXT` | — | Validation status (e.g. `PASSED_VALIDATION`, `LIMITED_BUSINESS_COVERAGE`) |

### Business Metrics (per SME category)
Categories: `Accommodation`, `Food_Beverage`, `Wellness`, `Retail_Handicrafts`, `Activity_Tour`
- `"business_count_<Category>"` (`BIGINT`)
- `"business_density_<Category>"` (`DOUBLE PRECISION`, count per km²)

### POI & Transport Metrics (per group)
Groups: `Coastal_Asset`, `Nature_Asset`, `Cultural_Attraction`, `Tourism_Activity`, `Transport_Access`
- `"distance_to_nearest_<Group>_m"` (`DOUBLE PRECISION`, `NULL` if none)
- `"count_<Group>_within_2km"` (`BIGINT`)
- `"count_<Group>_within_5km"` (`BIGINT`)

---

## 3. Individual Businesses

Businesses are normalized into two tables because a single Google Place (`business_id`) can belong to multiple SME categories.

### `sme_businesses`
| Column | Type | Key / Index | Description |
|---|---|---|---|
| `business_id` | `TEXT` | **PK** | Google Place ID |
| `pipeline_run_id` | `TEXT` | FK → `pipeline_runs(pipeline_run_id)`, B-tree | Pipeline run that produced this record |
| `business_name` | `TEXT` | — | Business display name |
| `gps_latitude` | `DOUBLE PRECISION` | — | Latitude |
| `gps_longitude` | `DOUBLE PRECISION` | — | Longitude |
| `gn_id` | `TEXT` | FK → `admin_gn_boundaries(gn_id)`, B-tree | Assigned GN division ID |
| `ds_id` | `TEXT` | NOT NULL, FK → `admin_ds_divisions(ds_id)`, B-tree | Assigned DS division ID |
| `assignment_method` | `TEXT` | — | `Within` or `Snapped` |
| `google_rating` | `DOUBLE PRECISION` | — | Google rating |
| `review_count` | `INTEGER` | — | User rating count |
| `business_status` | `TEXT` | — | e.g., `OPERATIONAL` |
| `data_collection_at` | `TIMESTAMPTZ` | — | Extraction timestamp |
| `data_source` | `TEXT` | — | Source label (`Google Places API (New)`) |
| `geometry` | `geometry(POINT, 4326)` | `GIST` | PostGIS point geometry |

### `sme_business_categories`
| Column | Type | Key / Index | Description |
|---|---|---|---|
| `business_id` | `TEXT` | **PK**, FK → `sme_businesses(business_id) ON DELETE CASCADE` | Business ID |
| `business_category` | `TEXT` | **PK**, B-tree | SME category (`Accommodation`, `Food_Beverage`, `Wellness`, `Retail_Handicrafts`, `Activity_Tour`) |
| `ds_id` | `TEXT` | NOT NULL, FK → `admin_ds_divisions(ds_id)`, B-tree | DS division ID |

### Convenience View: `v_sme_business_records`
Pre-joins `sme_businesses` and `sme_business_categories` into one flat row per `(business_id, business_category)`.

---

## 4. Individual POIs & Attractions

### `ds_poi_attractions`
| Column | Type | Key / Index | Description |
|---|---|---|---|
| `osm_uid` | `TEXT` | **PK** | Unique OSM identifier (`node_<id>`, `way_<id>`, `relation_<id>`) |
| `pipeline_run_id` | `TEXT` | FK → `pipeline_runs(pipeline_run_id)`, B-tree | Pipeline run that produced this record |
| `osm_element_type` | `TEXT` | — | `node`, `way`, or `relation` |
| `osm_element_id` | `BIGINT` | — | Numeric OSM element ID |
| `poi_name` | `TEXT` | — | POI name |
| `poi_group` | `TEXT` | B-tree (`poi_group, poi_subtype`) | `Coastal_Asset`, `Nature_Asset`, `Cultural_Attraction`, or `Tourism_Activity` |
| `poi_subtype` | `TEXT` | B-tree (`poi_group, poi_subtype`) | Subtype (e.g., `Beach`, `Buddhist_Temple`, `Surfing`) |
| `poi_point_on_surface_lat` | `DOUBLE PRECISION` | — | Representative point latitude |
| `poi_point_on_surface_lon` | `DOUBLE PRECISION` | — | Representative point longitude |
| `poi_area_km2` | `DOUBLE PRECISION` | — | Equal-area km² for polygonal POIs (`NULL` for points/lines) |
| `geometry_type` | `TEXT` | — | `node`, `way`, or `relation` |
| `primary_gn_id` | `TEXT` | FK → `admin_gn_boundaries(gn_id)`, B-tree | Primary GN division ID |
| `ds_id` | `TEXT` | NOT NULL, FK → `admin_ds_divisions(ds_id)`, B-tree | DS division ID |
| `raw_osm_tags` | `JSONB` | `GIN` | Raw OpenStreetMap tags |
| `osm_extraction_at` | `TIMESTAMPTZ` | — | Extraction timestamp |
| `license_code` | `TEXT` | FK → `data_licenses(license_code)` | License code (e.g., `ODbL 1.0`) |
| `geometry` | `geometry(POINT, 4326)` | `GIST` | PostGIS point geometry |

### `poi_gn_intersections`
| Column | Type | Key / Index | Description |
|---|---|---|---|
| `osm_uid` | `TEXT` | **PK**, FK → `ds_poi_attractions(osm_uid) ON DELETE CASCADE` | POI identifier |
| `gn_id` | `TEXT` | **PK**, FK → `admin_gn_boundaries(gn_id)`, B-tree | Intersecting GN division ID |
| `ds_id` | `TEXT` | NOT NULL, FK → `admin_ds_divisions(ds_id)`, B-tree | DS division ID |

### `data_licenses`
| Column | Type | Key / Index | Description |
|---|---|---|---|
| `license_code` | `TEXT` | **PK** | License identifier |
| `attribution_text` | `TEXT` | NOT NULL | Required attribution string |

### Convenience View: `v_ds_poi_attractions`
Joins `ds_poi_attractions` with `data_licenses` (`attribution_text`).

---

## 5. Administrative Boundaries & Run Metadata

### `admin_ds_divisions`
| Column | Type | Key / Index | Description |
|---|---|---|---|
| `ds_id` | `TEXT` | **PK** | DS division ID |
| `ds_name` | `TEXT` | — | DS division name |
| `district_name` | `TEXT` | — | District name |
| `destination_type` | `TEXT` | — | Destination type |
| `boundary_source` | `TEXT` | — | Boundary dataset source |
| `boundary_version_date` | `TEXT` | — | Boundary version date |
| `geometry` | `geometry(GEOMETRY, 4326)` | `GIST` | DS boundary polygon/multipolygon |

### `admin_gn_boundaries`
| Column | Type | Key / Index | Description |
|---|---|---|---|
| `gn_id` | `TEXT` | **PK** | GN division ID |
| `ds_id` | `TEXT` | NOT NULL, FK → `admin_ds_divisions(ds_id)`, B-tree | Parent DS division ID |
| `gn_name` | `TEXT` | — | GN division name |
| `gn_point_on_surface_lat` | `DOUBLE PRECISION` | — | Representative point latitude |
| `gn_point_on_surface_lon` | `DOUBLE PRECISION` | — | Representative point longitude |
| `boundary_source` | `TEXT` | — | Boundary dataset source |
| `boundary_version_date` | `TEXT` | — | Boundary version date |
| `geometry` | `geometry(GEOMETRY, 4326)` | `GIST` | GN boundary polygon/multipolygon |

### `pipeline_runs`
| Column | Type | Key / Index | Description |
|---|---|---|---|
| `pipeline_run_id` | `TEXT` | **PK** | Pipeline execution ID |
| `source_name` | `TEXT` | — | Source label |
| `data_collection_date` | `TIMESTAMPTZ` | — | Run timestamp |
| `ds_ids` | `JSONB` | — | Sorted JSON array of DS division IDs synced in this run |

> **DSS Snapshot Note:** The database stores the latest state per `gn_id`, `business_id`, and `osm_uid`. For reproducible scoring evidence, read `gn_division_master`, `sme_businesses`, and `ds_poi_attractions` inside a single `BEGIN ISOLATION LEVEL REPEATABLE READ` transaction and persist an immutable DSS input/evidence snapshot alongside the model output.

---

## 6. Example SQL Queries for the DSS Model

```sql
-- 1. Load DSS model input for a DS division (with DS & district names)
SELECT m.*, d.ds_name, d.district_name
FROM public.gn_division_master m
JOIN public.admin_ds_divisions d ON m.ds_id = d.ds_id
WHERE m.ds_id = 'LK3239';

-- 2. Get all individual businesses in a GN division (with categories aggregated)
SELECT b.business_id, b.business_name, b.google_rating, b.review_count,
       b.gps_latitude, b.gps_longitude,
       ARRAY_AGG(c.business_category) AS categories
FROM public.sme_businesses b
JOIN public.sme_business_categories c ON b.business_id = c.business_id
WHERE b.gn_id = 'LK3239005'
GROUP BY b.business_id;

-- 3. Get all POIs intersecting a GN division (including multi-GN beaches/parks)
SELECT p.osm_uid, p.poi_name, p.poi_group, p.poi_subtype, p.poi_area_km2,
       p.poi_point_on_surface_lat, p.poi_point_on_surface_lon
FROM public.poi_gn_intersections i
JOIN public.ds_poi_attractions p ON i.osm_uid = p.osm_uid
WHERE i.gn_id = 'LK3239005';
```
