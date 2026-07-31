# Tourism SME Location Data Collection Pipeline (Sri Lanka)

A robust, reproducible, low-cost data-collection and spatial enrichment pipeline built for research on tourism SMEs in Sri Lanka.

This pipeline integrates **official Grama Niladhari (GN) division administrative boundaries** (HDX COD-AB Admin Level 4) from the Survey Department of Sri Lanka to collect, normalize, spatially filter, enrich, and validate tourism SME location data.

---

## 1. Core Spatial Principle

**Google Places Nearby Search circles are used SOLELY as candidate-discovery buffers.**

The search radius is **not** treated as the town boundary or final inclusion criterion. The final study location is an official Grama Niladhari (GN) Division or a contiguous dissolved cluster of GN Divisions.

### Inclusion Rule
> **“A business is included as a focal SME case if and only if its Google Places coordinate falls strictly inside the official selected GN-division polygon or dissolved GN-cluster polygon.”**

Canonical administrative keys are official Survey Department **P-codes** (e.g. `LK4XXXXXXX`). District names, DS Division names, and GN names are used strictly for reporting and validation, never as primary spatial join keys.

---

## 2. Methodology Wording for Research Publications

> **“Google Places API circular searches were used solely to retrieve candidate establishments. Final inclusion of a focal tourism SME required its returned geographic coordinate to fall strictly within the selected official Grama Niladhari Division polygon, or a dissolved cluster of contiguous selected GN polygons. GN boundaries were sourced from the Sri Lanka Subnational Administrative Boundaries (COD-AB) dataset, derived from the Survey Department of Sri Lanka.”**

---

## 3. Dual Spatial Datasets (Focal Cases vs. Market Context)

The pipeline explicitly maintains two distinct spatial datasets:

1. **Focal SME Cases** (`output/location_level_sme_cases_cleaned.csv`):
   * Establishments whose coordinates fall **strictly inside** selected official GN/cluster polygons.
   * Used for location-level modeling and main statistical analysis.

2. **Market Context Businesses** (`output/google_places_candidates_raw.csv`):
   * All valid, unique candidate establishments retrieved within the Google search coverage circles, including businesses in neighbouring GN divisions.
   * Used for spatial competitor-density calculations ($2\text{ km}$ and $5\text{ km}$ same-category counts).
   * *Rationale*: A focal SME located near a GN boundary competes with nearby businesses across administrative lines. Competitor pressure is geographical, not restricted by administrative borders.

---

## 4. Project Directory Structure

```
tourism_sme_collector/
│
├── README.md                          # Comprehensive pipeline & spatial methodology guide
├── requirements.txt                    # Python dependencies (geopandas, pyogrio, shapely, pyproj)
├── .env.example                       # API key environment template
├── .gitignore                         # Secret, cache, output, and log exclusion rules
│
├── config/
│   ├── settings.yaml                  # Global parameters (boundary file paths, CRS EPSG:5234, field masks)
│   ├── field_masks.py                 # Google Places API (New) named field mask constants
│   └── category_mapping.yaml          # Category codes and Google primary type mappings
│
├── input/
│   ├── admin_boundaries/              # Place HDX COD-AB ADM4 shapefiles (.shp, .dbf, .shx, .prj) here
│   │   └── .gitkeep
│   ├── town_sampling_frame.csv        # GN P-code sampling frame
│   └── category_queries.csv           # 5 broad SME categories & search queries
│
├── cache/                             # Local HTTP cache (Git ignored)
│   ├── google_places/                 # {town_id}/{category}/raw_nearby_response.json
│   └── osm_roads/                     # {town_id}/overpass_roads.json
│
├── output/                            # Output CSVs, GeoJSON, and reports (Git ignored)
│   ├── location_level_sme_cases_raw.csv
│   ├── location_level_sme_cases_cleaned.csv
│   ├── google_places_candidates_raw.csv
│   ├── inside_selected_boundaries.csv
│   ├── outside_selected_boundaries.csv
│   ├── boundary_edge_review.csv
│   ├── invalid_coordinate_candidates.csv
│   ├── selected_tourism_location_boundaries.geojson
│   ├── selected_tourism_location_boundary_metadata.csv
│   ├── location_search_parameters.csv
│   ├── review_queue.csv
│   ├── collection_log.csv
│   └── data_quality_report.json
│
├── logs/
│   └── collection.log
│
├── src/
│   ├── main.py                        # Typer CLI application entry point
│   ├── boundary_loader.py             # GN boundary loader, dissolve engine, & search parameter calculator
│   ├── config_loader.py               # YAML & environment variable validation parser
│   ├── google_places_client.py        # REST client for Google Places API (New)
│   ├── overpass_client.py             # REST client for OSM Overpass API
│   ├── cache_manager.py               # Local JSON response cache manager
│   ├── data_normalizer.py             # Parses raw API responses into unified schema
│   ├── competitor_calculator.py       # BallTree Haversine competitor count engine (Dual Dataset)
│   ├── road_distance_calculator.py    # Metric road distance engine (Shapely + EPSG:5234)
│   ├── validator.py                   # Spatial point-in-polygon predicate & multi-location conflict engine
│   └── report_generator.py            # Generates data quality report JSON with GN metrics
│
└── tests/                             # Pytest test suite
    ├── test_boundary_loader.py        # GN dissolve, contiguity, and search radii tests
    ├── test_spatial_predicates.py      # Spatial point-in-polygon inside/outside/edge tests
    ├── test_haversine.py
    ├── test_deduplication.py
    └── test_competitor_counts.py
```

---

## 5. Boundary Data Installation & Configuration Setup

### Step 1: Download Official ADM4 Boundaries
1. Download the **Sri Lanka Subnational Administrative Boundaries (COD-AB)** dataset from the Humanitarian Data Exchange (HDX) / Survey Department of Sri Lanka.
2. Extract the downloaded shapefile files (`lka_admbnda_adm4_gn.shp`, `.dbf`, `.shx`, `.prj`) into:
   `input/admin_boundaries/`

### Step 2: Configure Field Mappings in `config/settings.yaml`
Ensure `config/settings.yaml` reflects your downloaded dataset version and attribute column names:
```yaml
boundary:
  source_file: "input/admin_boundaries/lka_admbnda_adm4_gn.shp"
  source_name: "HDX COD-AB Sri Lanka ADM4 / Survey Department of Sri Lanka"
  dataset_version: "2024_v1"
  source_crs_expected: "EPSG:4326"
  working_crs: "EPSG:5234"  # Sri Lanka Metric Grid (Kandawala)
  field_mapping:
    gn_pcode: "ADM4_PCODE"
    gn_name: "ADM4_EN"
    ds_pcode: "ADM3_PCODE"
    ds_name: "ADM3_EN"
    district_pcode: "ADM2_PCODE"
    district_name: "ADM2_EN"
  allow_noncontiguous_cluster: false
```

### Step 3: Configure Sampling Frame (`input/town_sampling_frame.csv`)
Use official Survey Department GN P-codes as join keys:
```csv
Town_ID,Tourism_Location_Label,District,DS_Division,GN_PCODEs,Boundary_Type,Boundary_Source,Search_Buffer_m,Selected,Notes
T001,Mirissa,Matara,Weligama,LK4001,Single_GN_Division,HDX COD-AB ADM4,500,Yes,Mirissa tourism area
T002,Hikkaduwa_Tourism_Area,Galle,Hikkaduwa,LK4002;LK4003,Dissolved_GN_Cluster,HDX COD-AB ADM4,750,Yes,Contiguous two-GN cluster
```
* **Contiguity**: For multi-GN clusters, listed P-codes must be contiguous (touching or intersecting) unless `allow_noncontiguous_cluster: true` is configured.

---

## 6. CLI Execution Workflow

```bash
# 1. Validate boundary shapefile and GN P-codes
python -m src.main validate-boundaries

# 2. Generate dissolved location polygons & search parameters
python -m src.main prepare-locations

# 3. Preview collection plan (Dry-Run mode, 0 API calls)
python -m src.main collect --dry-run

# 4. Run live API collection (or resume)
python -m src.main collect --yes

# 5. Process candidate point-in-polygon spatial classification & features
python -m src.main process

# 6. Run data quality cleaning & export reports
python -m src.main validate-data

# 7. Run automated test suite
python -m pytest -v
```

---

## 7. Data Limitations & Academic Notes

1. **Digital Listing Bias**: Google Places API records represent establishments with a digital footprint, not a total census of all informal SMEs.
2. **Boundary Precision**: returned Google Places coordinates are tested strictly against official GN polygons. A business operating near a border may be classified differently by commercial search engines, but official GN polygon inclusion provides an objective, reproducible academic rule.
3. **Road & Transit Proxies**: Distances to bus stations and main roads represent spatial metric proxies (`EPSG:5234` shortest spatial distance), not driving network navigation times.
4. **Manual Quality Review**: Establishments flagged in `output/review_queue.csv` or `output/boundary_edge_review.csv` must be reviewed before final econometric model training.
