# Tourism SME & Spatial Data Collection Pipeline (DS/GN Model)

A robust, reproducible, and beginner-friendly data collection, spatial join, feature engineering, and baseline aggregation pipeline built for research on **Tourism Small and Medium Enterprises (SMEs)** and infrastructure accessibility in Sri Lanka.

This pipeline operates on two official, government-defined spatial administrative layers from the Survey Department of Sri Lanka:
- **DS Division (Divisional Secretariat)**: Top-level administrative selection and query boundary (e.g., Weligama `LK3239`).
- **GN Division (Grama Niladhari)**: Authoritative local administrative sub-unit (e.g., Mirissa Udupila `LK3239180`) — the primary unit of spatial join, feature computation, accessibility analysis, and POI distance calculation.

---

## 📘 Beginner's Guide: Core Concepts

If you are new to Geographic Information Systems (GIS) or data pipelines, here are the key concepts used in this project:

1. **DS Division (Admin Level 3)**:
   - Sri Lanka is divided into Divisional Secretariat (DS) divisions.
   - In this pipeline, DS divisions act as the high-level input filter. You can choose which DS divisions to harvest data for (e.g., Weligama, Hikkaduwa, Ella).

2. **GN Division (Admin Level 4)**:
   - Each DS division contains multiple smaller Grama Niladhari (GN) divisions (sub-units).
   - All business density metrics, bus stop counts, main road crossings, and attraction distance metrics are calculated at this fine-grained GN division level.

3. **Point-On-Surface (`representative_point()`)**:
   - Standard centroid calculations for curved or horseshoe-shaped administrative boundaries can sometimes fall outside the actual land polygon (e.g., in a bay or ocean).
   - We calculate a guaranteed **Point-On-Surface** strictly inside the land polygon of every GN and DS division to compute accurate distances.

4. **Projected Equal-Area Metric CRS (`EPSG:5234`)**:
   - Latitudes and longitudes (`EPSG:4326`) use degrees, which cannot be used directly for accurate area calculations in square kilometers ($km^2$).
   - We reproject all geographic shapes into Sri Lanka's national projected coordinate system (**Kandawala / SLD99 - `EPSG:5234`**) to compute exact areas in $km^2$ and densities per $km^2$.

5. **Multi-Source Data Integration**:
   - **Google Maps (Google Places API)**: Discovers active SME businesses across 5 categories (Accommodation, Food & Beverage, Wellness, Retail/Handicrafts, Activity/Tours).
   - **OpenStreetMap (Overpass API)**: Harvesters accessibility features (bus stops, main roads, railway stations, taxi stands) and permanent tourist attractions (beaches, viewpoints, nature reserves, temples, heritage sites).

---

## 🎯 Target DS Division Selection (`input/ds_division_selection.csv`)

You can manually specify which DS divisions to process by editing [`input/ds_division_selection.csv`](file:///e:/Projects/Map%20Api%20Data%20collect/input/ds_division_selection.csv). 
- Set `Selected` to `Yes` for target divisions.
- Set `Destination_Type` to classify the tourism character of the DS division (e.g., `Coastal`, `Surfing`, `Heritage`, `Adventure`, `Nature`). This label is automatically propagated to all GN divisions under that DS division in the final master dataset.

### Standard Reference Table of Key Tourism DS Divisions:

| District Name | DS Division ID | Official DS Division Name | Selected | Destination Type | Tourism Hub Highlights |
|---|---|---|---|---|---|
| **Matara** | `LK3239` | **Weligama** | Yes | Surfing | Mirissa Beach, Weligama Beach, surfing spots, coastal railway line |
| **Galle** | `LK3136` | **Hikkaduwa** | No | Coastal | Coral reef, diving centers, beach tourism strip |
| **Galle** | `LK3154` | **Habaraduwa** | No | Coastal | Unawatuna Beach, Koggala Lake & coastal resort hub |
| **Matara** | `LK3242` | **Matara Four Gravets** | No | Heritage | Urban commercial center, Fort & coastal hub |
| **Hambantota** | `LK3333` | **Tangalle** | No | Coastal | Southern beaches, lagoon assets, coastal tourism |
| **Badulla** | `LK8136` | **Ella** | No | Adventure | Nine Arches Bridge, Ella Rock, mountain adventure hub |
| **Nuwara Eliya** | `LK2312` | **Nuwara Eliya** | No | Nature | Lake Gregory, tea plantations, hill country resort hub |

> ⚠️ **Important Note on DS Division IDs**: Always use the official Admin 3 ID from `lka_admin3.geojson` (e.g. `LK3239` for Weligama, not `LK3203` which is Pitabaddara).

---

## 🚀 Execution Guide & Command Order

Execute commands from the project root folder using PowerShell or Command Prompt.

### Step 1: Environment Setup
Ensure Python 3.10+ is installed and install required dependencies:
```bash
pip install -r requirements.txt
```
Copy `.env.example` to `.env` and configure your credentials:
```env
GOOGLE_PLACES_API_KEY=your_actual_google_places_api_key_here
SUPABASE_URL=your_supabase_project_url        # Optional: for PostGIS cloud export
SUPABASE_SERVICE_KEY=your_service_role_key   # Optional: for PostGIS cloud export
```

### Step 2: Configure & Inspect Target DS Divisions
Open [`input/ds_division_selection.csv`](file:///e:/Projects/Map%20Api%20Data%20collect/input/ds_division_selection.csv) and set `Selected = Yes` for the DS divisions you wish to harvest.

To verify your active selection in the terminal:
```bash
python -m src.main show-selection
```

### Step 3: Validate Official Boundary Files
Verifies that `input/admin_boundaries/lka_admin3.geojson` (DS boundaries) and `input/admin_boundaries/lka_admin4.geojson` (GN boundaries) load correctly and have valid topology:
```bash
python -m src.main validate-boundaries
```

### Step 4: Run Automated Tests
Runs the offline test suite (46 tests covering business classification/filtering, saturated-GN subdivision, spatial bounding box checks, bus stop deduplication, database export, and pipeline mergers):
```bash
# Run all tests across the project
python -m pytest -v

# Run business classification, filtering & subdivision tests
python -m pytest tests/test_business_classification.py -v

# Run only spatial bounding-box & coordinate sanity tests
python -m pytest tests/test_spatial_bounds.py -v

# Run only pipeline logic tests
python -m pytest tests/test_ds_gn_pipeline.py -v
```

### Step 5: Execute the Data Pipeline (`run-ds-gn-pipeline`)

#### Option A: Target a Specific DS Division (Recommended for focused harvesting)
Runs Parts A through H for a specific DS division (e.g., Weligama `LK3239`), with an optional `--destination-type` override:
```bash
python -m src.main run-ds-gn-pipeline --ds-id LK3239 --destination-type Surfing
```

#### Option B: Process All Selected DS Divisions from `ds_division_selection.csv`
Harvests data for all DS divisions marked `Selected = Yes` (using `Destination_Type` values defined in the CSV):
```bash
python -m src.main run-ds-gn-pipeline
```

#### Option C: Preview Operations Without Network Calls (`--dry-run`)
Prepares boundaries, points-on-surface, and target counts without issuing Google Places or OSM Overpass API requests:
```bash
python -m src.main run-ds-gn-pipeline --ds-id LK3239 --dry-run
```

#### Option D: Force Fresh Live API Requests (Bypass Local Cache)
By default, the pipeline uses local cache (`--resume`). Use `--no-resume` to bypass the cache and fetch fresh live data:
```bash
python -m src.main run-ds-gn-pipeline --ds-id LK3239 --no-resume
```

#### Option E: Run Pipeline and Automatically Export to Supabase / PostGIS
Runs the complete pipeline and automatically uploads the output datasets and geometries to your Supabase PostgreSQL database:
```bash
python -m src.main run-ds-gn-pipeline --ds-id LK3239 --db-export
```

### Step 6: (Optional) Manually Sync Outputs to Database (`sync-db`)
If you have already generated datasets in the `output/` folder and want to upload them to Supabase PostgreSQL + PostGIS without re-running data collection:
```bash
python -m src.main sync-db
```

### 💡 Quick Flag Reference for `run-ds-gn-pipeline`

| Flag | Default | Description |
|---|---|---|
| `--ds-id <ID>` | `None` | Restricts pipeline execution to a single DS division ID (e.g. `LK3239`). |
| `--destination-type <TYPE>` | `None` | Specifies destination type (e.g. `Coastal`, `Surfing`) for the target DS division. |
| `--resume` / `--no-resume` | `--resume` | Controls whether to read from local API response cache. |
| `--dry-run` | `False` | Validates boundaries and previews scope without making network calls. |
| `--db-export` | `False` | Automatically uploads generated outputs to Supabase / PostGIS upon completion. |

---

## 🧱 8-Stage Pipeline Architecture (Parts A – H)

```mermaid
flowchart TD
    A["Part A: Boundary Preparation\n(Load lka_admin3 & lka_admin4, compute Point-on-Surface)"] --> B["Part B: Business Collection\n(Query Google Places API per GN division)"]
    B --> C["Part C: Business Summarizer\n(Compute category counts & densities per km²)"]
    C --> D["Part D: Accessibility Analyzer\n(Query OSM for bus stops, roads, rail, & taxi)"]
    D --> E["Part E: DS POI Harvester\n(Harvest 4 attraction groups from OSM & classify)"]
    E --> F["Part F: POI Distance Summary\n(Compute geodesic distances & 2km/5km POI counts)"]
    F --> G["Part G: Merged Master Dataset\n(Unite Parts C, D, & F into gn_division_master_dataset.csv)"]
    G --> H["Part H: Validation Suite\n(Execute 7 automated quality checks H.1 - H.7)"]
```

### Stage Details:

1. **Part A — Boundary Preparation (`src/ds_gn_boundary_manager.py`)**:
   - Loads `lka_admin3.geojson` (DS boundaries) and `lka_admin4.geojson` (GN boundaries).
   - Computes `representative_point()` (Point-On-Surface) for 14,043 GN divisions and 339 DS divisions.

2. **Part B — Business Collection, Classification & Subdivision (`src/gn_business_collector.py`, `src/business_classifier.py`, `src/google_places_client.py`)**:
   - Queries Google Places API (New) per GN division across 5 SME categories (**Accommodation**, **Food_Beverage**, **Wellness**, **Retail_Handicrafts**, **Activity_Tour**) using targeted `includedTypes` and `excludedTypes` configured in [`input/category_queries.csv`](file:///e:/Projects/Map%20Api%20Data%20collect/input/category_queries.csv) and [`config/category_mapping.yaml`](file:///e:/Projects/Map%20Api%20Data%20collect/config/category_mapping.yaml).
   - Automatically subdivides saturated GN divisions (`>= 60` results or `truncated=True`) into `2×2` quadrant tiles (`raw_nearby_response_sub_*.json`) and merges/deduplicates results by `Business_ID`.
   - Filters non-tourism noise and controls multi-category overlaps via `BusinessClassifier` using `primaryType`, `types`, word-boundary keyword rules, and `allowed_secondary_pairs`, adding `Is_Primary_Category`, `Google_Primary_Type`, and `Google_Types` to each record.
   - Performs Point-in-Polygon joins and snaps out-of-boundary locations to the nearest GN division.

3. **Part C — Business Summarizer (`src/gn_business_summarizer.py`)**:
   - Computes per-category counts and densities per $km^2$ (`Business_Count_<Category>`, `Business_Density_<Category>`) using projected equal-area CRS `EPSG:5234`.
   - Deduplicates `Total_Business_Count` and `Total_Business_Density` by distinct `Business_ID` so multi-category businesses are counted once in GN totals.

4. **Part D — Accessibility Data (`src/gn_accessibility_analyzer.py` & `src/overpass_client.py`)**:
   - Queries OSM Overpass API for bus stops, bus stations, main roads (`trunk`, `primary`, `secondary`), railway stations, and taxi stands.
   - Deduplicates opposite-direction bus stops within a 50m threshold.
   - Computes `Bus_Stop_Count`, `Bus_Stop_Density_per_km2`, `Main_Road_Crosses_GN` (boolean 1/0), `Distance_to_Nearest_Main_Road_m`, `Has_Railway_Station` (boolean 1/0), `Distance_to_Nearest_Railway_Station_m`, and `Distance_to_Nearest_Taxi_Stand_m`.

5. **Part E — DS POI & Attraction Harvester (`src/ds_poi_harvester.py`)**:
   - Harvester tourist attraction POIs per DS division using fast key-grouped Overpass QL query (`out center qt;`).
   - Classifies POIs into 4 attraction groups (**Coastal_Asset**, **Nature_Asset**, **Cultural_Attraction**, **Tourism_Activity**) using [`config/osm_poi_taxonomy.yaml`](file:///e:/Projects/Map%20Api%20Data%20collect/config/osm_poi_taxonomy.yaml). Excludes general infrastructure (`Visitor_Amenity`, `Transport_Access`).

6. **Part F — POI Distance Summary (`src/gn_poi_distance_calculator.py`)**:
   - Computes geodesic distance from each GN Point-on-Surface to nearest attraction group and calculates POI counts within 2km and 5km radiuses.

7. **Part G — Merged Master Dataset (`src/gn_master_pipeline.py`)**:
   - Combines business summaries, accessibility metrics, and POI distance summaries into [`output/gn_division_master_dataset.csv`](file:///e:/Projects/Map%20Api%20Data%20collect/output/gn_division_master_dataset.csv).
   - Strictly conforms to the **Spatial Suitability Decision Support System Schema v1.0.0**:
     - Standardized lowercase `snake_case` column naming.
     - Automatically attaches mapped `destination_type` per DS division (from CLI `--destination-type` or `input/ds_division_selection.csv`).
     - Includes administrative coordinates, infrastructure distance metrics, industrial presence flag, and typed business counts/densities across 5 SME categories.
     - Provides nearest geodesic distance and 2km / 5km counts across 5 asset groups (including `Transport_Access`).
     - Applies strict pandas dtypes (`string`, `float64`, `Int64`, `bool`, `datetime64[ns]`).

8. **Part H — Validation Suite (`src/ds_gn_validator.py`)**:
   - Executes 8 automated validation checks (H.1 – H.8) to verify polygon containment, non-negative densities, CRS projections, taxonomy filtering, and coordinate alignment with the operational bounding box (`[5.91, 9.83] N`, `[79.52, 81.88] E`).

---

## 📁 Output Deliverables Directory (`output/`)

All generated datasets are stored in the `output/` directory:

| Deliverable File | Description & Contents Included | Primary Use Case |
|---|---|---|
| [`output/business_records_gn.csv`](file:///e:/Projects/Map%20Api%20Data%20collect/output/business_records_gn.csv) | Filtered & classified SME business records from Google Places API assigned to GN division IDs, including `Is_Primary_Category`, `Google_Primary_Type`, `Google_Types`, rating, and review counts. | SME location profiling & spatial analysis |
| [`output/gn_business_summary.csv`](file:///e:/Projects/Map%20Api%20Data%20collect/output/gn_business_summary.csv) | GN-level per-category counts & densities per $km^2$ across 5 SME categories, plus `Business_ID`-deduplicated `Total_Business_Count` and `Total_Business_Density`. | Supply-side density modeling |
| [`output/gn_accessibility_summary.csv`](file:///e:/Projects/Map%20Api%20Data%20collect/output/gn_accessibility_summary.csv) | Deduplicated bus stop density, main road crossing flag (`1`/`0`), distance to main roads, railway station availability (`1`/`0`), railway station distance, and taxi stand distance. | Transport accessibility & infrastructure research |
| [`output/ds_poi_attraction_master.csv`](file:///e:/Projects/Map%20Api%20Data%20collect/output/ds_poi_attraction_master.csv) | Master tourist attraction POI dataset classified into Coastal, Nature, Cultural, and Activity groups with Point-on-Surface & area metrics. | Attraction inventory & spatial clustering |
| [`output/gn_poi_distance_summary.csv`](file:///e:/Projects/Map%20Api%20Data%20collect/output/gn_poi_distance_summary.csv) | Geodesic distances from GN centers to nearest POI groups and 2km / 5km count radiuses. | Demand-side proximity & accessibility features |
| [`output/gn_division_master_dataset.csv`](file:///e:/Projects/Map%20Api%20Data%20collect/output/gn_division_master_dataset.csv) | **Unified Master Dataset (DSS Schema v1.0.0 Compliant)**: Final merged dataset strictly adhering to Decision Support System standards, containing administrative identifiers (`pipeline_run_id`, `ds_id`, `gn_id`, `gn_name`), `destination_type`, `gn_area_km2`, accessibility distances, `industrial_presence_flag`, 5 category SME counts & densities, and nearest distances & radius counts across all 5 POI groups (`Coastal_Asset`, `Nature_Asset`, `Cultural_Attraction`, `Tourism_Activity`, `Transport_Access`). | **Spatial Suitability Decision Support System (DSS)** & Machine Learning |

---

## 📁 Project Structure

```text
Map Api Data collect/
├── README.md                          # Comprehensive pipeline guide (This file)
├── requirements.txt                    # Python package dependencies
├── .env.example                       # API key configuration template
│
├── config/
│   ├── settings.yaml                  # Pipeline parameters, operational bbox, CRS (EPSG:5234), & thresholds
│   ├── category_mapping.yaml          # SME categories, Google Places type mappings & classification rules
│   └── osm_poi_taxonomy.yaml          # Standardized OSM POI taxonomy rules
│
├── input/
│   ├── admin_boundaries/              # Official boundary GeoJSON files
│   │   ├── lka_admin3.geojson         # DS Division boundaries (Admin Level 3)
│   │   └── lka_admin4.geojson         # GN Division boundaries (Admin Level 4)
│   ├── category_queries.csv           # SME category query types (includedTypes / excludedTypes)
│   └── ds_division_selection.csv      # Configurable DS division target selection frame
│
├── cache/                             # Local HTTP cache (Reduces API costs)
│   ├── google_places/                 # Cached Google Places API responses
│   └── osm_roads/                     # Cached OpenStreetMap Overpass API responses
│
├── output/                            # Generated Output Deliverables Directory
│   ├── business_records_gn.csv
│   ├── gn_business_summary.csv
│   ├── gn_accessibility_summary.csv
│   ├── ds_poi_attraction_master.csv
│   ├── gn_poi_distance_summary.csv
│   └── gn_division_master_dataset.csv
│
├── src/
│   ├── main.py                        # Typer CLI entry point (run-ds-gn-pipeline, sync-db, show-selection, etc.)
│   ├── spatial_bounds.py              # Centralized OperationalBBox & coordinate sanity validation engine
│   ├── ds_gn_boundary_manager.py      # Part A: GeoJSON boundary loader & Point-on-Surface engine
│   ├── business_classifier.py         # Tier 1 rule engine for business filtering & primary/secondary tagging
│   ├── gn_business_collector.py       # Part B: Google Places API harvester, GN subdivision & PIP join engine
│   ├── gn_business_summarizer.py      # Part C: Business count & density engine (EPSG:5234, deduplicated totals)
│   ├── google_places_client.py        # Google Places API (New) client with multi-type & tile cache support
│   ├── cache_manager.py               # File-system cache manager for Google Places (including sub-tiles) & OSM
│   ├── gn_accessibility_analyzer.py   # Part D: OSM transport & accessibility analyzer
│   ├── ds_poi_harvester.py            # Part E: DS-level attraction POI harvester & classifier
│   ├── gn_poi_distance_calculator.py  # Part F: Geodesic distance & radius count engine
│   ├── gn_master_pipeline.py          # Part G: Master dataset merger
│   ├── ds_gn_validator.py             # Part H: 8-check automated validation suite (H.1 - H.8)
│   ├── db_exporter.py                 # Optional: Supabase PostgreSQL + PostGIS cloud synchronization
│   ├── overpass_client.py             # Overpass REST client with endpoint rotator
│   └── utils.py                       # Logging, caching, & spatial utility helpers
│
└── tests/                             # Pytest automated test suite (46 offline tests)
    ├── test_business_classification.py # Tier 1 classifier, query types, GN subdivision & deduplicated totals tests
    ├── test_spatial_bounds.py         # Operational bbox, inclusive boundaries, & coordinate diagnostic tests
    ├── test_ds_gn_pipeline.py         # Pipeline logic, bus stop deduplication, & taxonomy tests
    ├── test_haversine.py              # Geodesic distance unit tests
    └── test_db_exporter.py            # PostGIS database export unit tests
```
