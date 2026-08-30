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

You can manually specify which DS divisions to process by editing [`input/ds_division_selection.csv`](file:///e:/Projects/Map%20Api%20Data%20collect/input/ds_division_selection.csv). Set `Selected` to `Yes` for target divisions.

### Standard Reference Table of Key Tourism DS Divisions:

| District Name | DS Division ID | Official DS Division Name | Tourism Hub Highlights |
|---|---|---|---|
| **Matara** | `LK3239` | **Weligama** | Mirissa Beach, Weligama Beach, surfing spots, coastal railway line |
| **Galle** | `LK3136` | **Hikkaduwa** | Coral reef, diving centers, beach tourism strip |
| **Galle** | `LK3154` | **Habaraduwa** | Unawatuna Beach, Koggala Lake & coastal resort hub |
| **Matara** | `LK3242` | **Matara Four Gravets** | Urban commercial center, Fort & coastal hub |
| **Hambantota** | `LK3333` | **Tangalle** | Southern beaches, lagoon assets, coastal tourism |
| **Badulla** | `LK8136` | **Ella** | Nine Arches Bridge, Ella Rock, mountain adventure hub |
| **Nuwara Eliya** | `LK2312` | **Nuwara Eliya** | Lake Gregory, tea plantations, hill country resort hub |

> ⚠️ **Important Note on DS Division IDs**: Always use the official Admin 3 ID from `lka_admin3.geojson` (e.g. `LK3239` for Weligama, not `LK3203` which is Pitabaddara).

---

## 🚀 Execution Guide & Command Order

Run all commands from the project root folder using PowerShell or Command Prompt.

### Step 1: Environment Setup
Ensure Python 3.10+ is installed and install required packages:
```bash
pip install -r requirements.txt
```
Copy `.env.example` to `.env` and set your Google Places API Key:
```env
GOOGLE_PLACES_API_KEY=your_actual_google_places_api_key_here
```

### Step 2: Configure Target DS Divisions
Open [`input/ds_division_selection.csv`](file:///e:/Projects/Map%20Api%20Data%20collect/input/ds_division_selection.csv) and set `Selected = Yes` for the DS divisions you wish to harvest.

### Step 3: Execute the Data Pipeline

#### Option A — Process All Selected DS Divisions in `ds_division_selection.csv`:
```bash
python -m src.main run-ds-gn-pipeline
```

#### Option B — Target a Specific DS Division (e.g., Weligama `LK3239`):
```bash
python -m src.main run-ds-gn-pipeline --ds-id LK3239
```

#### Option C — Force Fresh Live API Requests (Bypass local HTTP cache):
```bash
python -m src.main run-ds-gn-pipeline --ds-id LK3239 --no-resume
```

---

## 🧪 Automated Testing

To run the automated pytest verification suite (tests spatial point-in-polygon logic, bus stop deduplication, area calculations, and validation rules):

```bash
python -m pytest tests/test_ds_gn_pipeline.py
```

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

2. **Part B — Business Collection (`src/gn_business_collector.py`)**:
   - Queries Google Places API per GN division across 5 SME categories (**Accommodation**, **Food_Beverage**, **Wellness**, **Retail_Handicrafts**, **Activity_Tour**).
   - Performs Point-in-Polygon joins and snaps out-of-boundary locations to nearest GN division.

3. **Part C — Business Summarizer (`src/gn_business_summarizer.py`)**:
   - Computes flat business counts and density per $km^2$ using projected equal-area CRS `EPSG:5234`.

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

8. **Part H — Validation Suite (`src/ds_gn_validator.py`)**:
   - Executes 7 automated validation checks (H.1 – H.7) to verify polygon containment, non-negative densities, CRS projections, and taxonomy filtering.

---

## 📁 Output Deliverables Directory (`output/`)

All generated datasets are stored in the `output/` directory:

| Deliverable File | Description & Contents Included | Primary Use Case |
|---|---|---|
| [`output/business_records_gn.csv`](file:///e:/Projects/Map%20Api%20Data%20collect/output/business_records_gn.csv) | Raw SME business records collected from Google Places API assigned to GN division IDs with rating & review counts. | SME location profiling & spatial analysis |
| [`output/gn_business_summary.csv`](file:///e:/Projects/Map%20Api%20Data%20collect/output/gn_business_summary.csv) | GN-level flat counts & densities per $km^2$ across 5 SME categories. | Supply-side density modeling |
| [`output/gn_accessibility_summary.csv`](file:///e:/Projects/Map%20Api%20Data%20collect/output/gn_accessibility_summary.csv) | Deduplicated bus stop density, main road crossing flag (`1`/`0`), distance to main roads, railway station availability (`1`/`0`), railway station distance, and taxi stand distance. | Transport accessibility & infrastructure research |
| [`output/ds_poi_attraction_master.csv`](file:///e:/Projects/Map%20Api%20Data%20collect/output/ds_poi_attraction_master.csv) | Master tourist attraction POI dataset classified into Coastal, Nature, Cultural, and Activity groups with Point-on-Surface & area metrics. | Attraction inventory & spatial clustering |
| [`output/gn_poi_distance_summary.csv`](file:///e:/Projects/Map%20Api%20Data%20collect/output/gn_poi_distance_summary.csv) | Geodesic distances from GN centers to nearest POI groups and 2km / 5km count radiuses. | Demand-side proximity & accessibility features |
| [`output/gn_division_master_dataset.csv`](file:///e:/Projects/Map%20Api%20Data%20collect/output/gn_division_master_dataset.csv) | **Unified Master Dataset**: Merged dataset containing all business, accessibility, and attraction features per GN division. | **Primary Dataset for Machine Learning & DSS** |

---

## 📁 Project Structure

```text
Map Api Data collect/
├── README.md                          # Comprehensive pipeline guide (This file)
├── requirements.txt                    # Python package dependencies
├── .env.example                       # API key configuration template
│
├── config/
│   ├── settings.yaml                  # Pipeline parameters, CRS (EPSG:5234), & thresholds
│   ├── category_mapping.yaml          # SME categories & Google Places type mappings
│   └── osm_poi_taxonomy.yaml          # Standardized OSM POI taxonomy rules
│
├── input/
│   ├── admin_boundaries/              # Official boundary GeoJSON files
│   │   ├── lka_admin3.geojson         # DS Division boundaries (Admin Level 3)
│   │   └── lka_admin4.geojson         # GN Division boundaries (Admin Level 4)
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
│   ├── main.py                        # Typer CLI entry point (run-ds-gn-pipeline)
│   ├── ds_gn_boundary_manager.py      # Part A: GeoJSON boundary loader & Point-on-Surface engine
│   ├── gn_business_collector.py       # Part B: Google Places API harvester & PIP join engine
│   ├── gn_business_summarizer.py      # Part C: Business count & density engine (EPSG:5234)
│   ├── gn_accessibility_analyzer.py   # Part D: OSM transport & accessibility analyzer
│   ├── ds_poi_harvester.py            # Part E: DS-level attraction POI harvester & classifier
│   ├── gn_poi_distance_calculator.py  # Part F: Geodesic distance & radius count engine
│   ├── gn_master_pipeline.py          # Part G: Master dataset merger
│   ├── ds_gn_validator.py             # Part H: 7-check automated validation suite
│   ├── overpass_client.py             # Overpass REST client with endpoint rotator
│   └── utils.py                       # Logging, caching, & spatial utility helpers
│
└── tests/                             # Pytest automated test suite
    └── test_ds_gn_pipeline.py
```
