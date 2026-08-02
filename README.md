# Tourism SME Location Data Collection & Baseline Aggregation Pipeline

A robust, reproducible, and beginner-friendly data collection, spatial enrichment, and feature aggregation pipeline built for research on **Tourism Small and Medium Enterprises (SMEs)** in Sri Lanka.

This pipeline integrates **official Grama Niladhari (GN) division administrative boundaries** (HDX COD-AB Admin Level 4) from the Survey Department of Sri Lanka to discover, normalize, spatially classify, enrich, and aggregate business records into zone-level baseline profiles for **Decision Support Systems (DSS)** and econometrics research.

---

## 💡 How the Pipeline Works (For Beginners)

Imagine you want to study how many hotel, restaurant, and tour businesses exist in a famous beach town like **Mirissa**, how close they are to main roads or bus stations, and how many competitors surround them.

Instead of guessing town boundaries, this pipeline follows a strict, step-by-step 4-stage process:

```mermaid
flowchart TD
    A["1. Prepare Boundaries & Search Areas\n(Load GN Division polygons & compute center points)"] --> B["2. Harvest Candidates\n(Fetch Places from Google Places & OSM Overpass)"]
    B --> C["3. Spatial Point-in-Polygon & Distance Calculations\n(Classify inside GN polygons, compute 2km/5km competitors, bus & road distances)"]
    C --> D["4. Baseline Feature Aggregation\n(Aggregate into (Location_ID, SME_Category) baseline rows & DSS feature grid)"]
```

1. **Prepare Boundaries (`prepare-locations`)**: Dissolves official GN Division polygons for selected tourism towns (e.g. Mirissa, Hikkaduwa) and calculates search points and discovery radii.
2. **Harvest Candidates (`collect`)**: Queries Google Places and OpenStreetMap APIs to harvest potential tourism businesses. Uses a local JSON cache to save cost and avoid duplicate API calls.
3. **Spatial Filtering & Enrichment (`process` & `validate-data`)**: Tests business GPS coordinates strictly against official GN Division boundary polygons. Computes distance to nearest bus station, distance to nearest main road, and competitor density (2 km and 5 km).
4. **Baseline Feature Aggregation (`aggregate-baseline`)**: Summarizes cleaned business records into **one row per `(Location_ID, SME_Category)` pair**. This generates baseline feature tables, a full 5-category grid, data dictionaries, and summary reports for downstream decision support models.

---

## 🎯 The Five Canonical SME Categories

The pipeline categorizes all tourism businesses into five standardized canonical categories:

1. **Accommodation** (Hotels, guest houses, resorts, homestays, hostels)
2. **Food_Beverage** (Restaurants, cafes, bakeries, juice bars)
3. **Activity_Tour** (Tour operators, travel agencies, surf schools, diving centers)
4. **Wellness** (Spas, ayurvedic centers, massage centers, yoga retreats)
5. **Retail_Handicrafts** (Souvenir shops, handicraft stores, gem shops, tea shops)

---

## 📍 Core Spatial Inclusion Rule

> **“A business is included as a focal SME case if and only if its Google Places coordinate falls strictly inside the official selected GN-division polygon or dissolved GN-cluster polygon.”**

- Circular API search radii are used **solely** for discovering candidate businesses.
- Primary join keys are official Survey Department **P-codes** (e.g. `LK3239205`).

### Dual Datasets (Focal Cases vs. Market Context)
- **Focal SME Cases** (`output/location_level_sme_cases_cleaned.csv`): Businesses located **strictly inside** official location boundaries.
- **Market Context** (`output/intermediates/google_places_candidates_raw.csv`): All candidates discovered within search circles, including neighbouring towns. Used to calculate competitor counts within 2 km and 5 km (since competitors across a town border still exert competitive pressure).

---

## 📁 Directory Structure & File Organization

Outputs are organized cleanly into primary deliverables in `output/`, raw candidate files in `output/intermediates/`, and logs in `output/logs/`:

```text
tourism_sme_collector/
├── README.md                          # Beginner-friendly guide and sitemap
├── requirements.txt                    # Dependencies (geopandas, pandas, typer, shapely, pyproj)
├── .env.example                       # API key configuration template
│
├── config/
│   ├── settings.yaml                  # Pipeline parameters, CRS (EPSG:5234), & quality thresholds
│   ├── category_mapping.yaml          # Category codes and Google Places primary type mappings
│   └── field_masks.py                 # Google Places API field mask specifications
│
├── input/
│   ├── admin_boundaries/              # HDX COD-AB ADM4 shapefile (.shp, .geojson)
│   ├── town_sampling_frame.csv        # GN P-code location selection frame
│   └── category_queries.csv           # Category search templates
│
├── cache/                             # Local HTTP cache (saves API costs)
│   ├── google_places/                 # Cached Google Places API responses
│   └── osm_roads/                     # Cached OpenStreetMap road responses
│
├── output/                            # Main Deliverables Directory
│   ├── location_category_baseline_features.csv            (Main Zone-Level DSS Table)
│   ├── location_category_feature_grid.csv                 (Full Location x 5 Category Grid)
│   ├── location_category_baseline_features_data_dictionary.csv
│   ├── location_category_aggregation_summary.md           (Execution Summary Report)
│   ├── location_level_sme_cases_cleaned.csv               (Cleaned Business-Level SME Dataset)
│   ├── selected_tourism_location_boundaries.geojson        (Dissolved Location Polygons)
│   ├── selected_tourism_location_boundary_metadata.csv     (GN Cluster Area & Metadata)
│   ├── location_search_parameters.csv                     (Discovery Radii & Center Points)
│   │
│   ├── intermediates/                                     (Intermediate Data & Classifications)
│   │   ├── google_places_candidates_raw.csv
│   │   ├── inside_selected_boundaries.csv
│   │   ├── outside_selected_boundaries.csv
│   │   ├── location_level_sme_cases_raw.csv
│   │   ├── gn_name_to_pcode_reference.csv
│   │   └── review_queue.csv                               (Exported only if non-empty)
│   │
│   └── logs/                                              (System Audit Logs)
│       ├── collection_log.csv
│       └── data_quality_report.json
│
├── src/
│   ├── main.py                        # Typer CLI application entry point
│   ├── baseline_aggregator.py         # Zone-level baseline feature aggregation & validation module
│   ├── boundary_loader.py             # GN boundary loader & search parameter generator
│   ├── config_loader.py               # YAML configuration & environment validator
│   ├── google_places_client.py        # REST client for Google Places API
│   ├── overpass_client.py             # REST client for OSM Overpass API
│   ├── cache_manager.py               # Local JSON response cache manager
│   ├── data_normalizer.py             # Parses API responses into unified schema
│   ├── competitor_calculator.py       # BallTree Haversine competitor count engine (Self-excluding)
│   ├── road_distance_calculator.py    # Metric road distance engine (Shapely + EPSG:5234)
│   ├── validator.py                   # Point-in-polygon spatial classification engine
│   └── report_generator.py            # Data quality report JSON generator
│
└── tests/                             # Pytest automated test suite
    ├── test_baseline_aggregator.py    # Baseline aggregation & validation rule tests
    ├── test_boundary_loader.py        # GN dissolve and boundary loader tests
    ├── test_spatial_predicates.py      # Spatial point-in-polygon tests
    ├── test_competitor_counts.py      # Competitor self-exclusion & BallTree tests
    ├── test_deduplication.py
    └── test_haversine.py
```

---

## 🚀 Quick Start Guide (Step-by-Step)

### Step 1: Environment Setup
1. Clone repository and install dependencies:
   ```bash
   python -m venv .venv
   .venv\Scripts\activate  # On Windows
   pip install -r requirements.txt
   ```
2. Copy `.env.example` to `.env` and add your Google Maps API Key:
   ```env
   GOOGLE_MAPS_API_KEY=your_actual_api_key_here
   ```

### Step 2: Run Pipeline Commands

Run commands step-by-step using the CLI:

```bash
# 1. Validate input sampling frame CSV and category query templates
python -m src.main validate-inputs

# 2. Validate boundary shapefile and GN P-code mappings
python -m src.main validate-boundaries

# 3. Generate dissolved location polygons & search parameters
python -m src.main prepare-locations

# 4. Preview harvesting plan (Dry-Run mode: 0 API requests)
python -m src.main collect --dry-run

# 5. Execute live candidate harvesting (Uses local cache automatically)
python -m src.main collect --yes

# (Optional) Harvest for a single town or category only:
# python -m src.main collect --town-id T001 --category Accommodation --yes

# 6. Process candidate point-in-polygon spatial classification & spatial features
python -m src.main process

# 7. Run data cleaning, generate quality reports, and auto-aggregate baseline features
python -m src.main validate-data

# 8. (Optional) Run/Re-run baseline feature aggregation stage independently
python -m src.main aggregate-baseline

# 9. Run complete automated test suite
python -m pytest
```

---

## 💻 Full CLI Command Reference Table

| Step | Command | Description | Useful Flags / Options |
|---|---|---|---|
| **1** | `python -m src.main validate-inputs` | Validates schema of `town_sampling_frame.csv` and `category_queries.csv`. | N/A |
| **2** | `python -m src.main validate-boundaries` | Validates ADM4 boundary shapefile, CRS projection, and mapped P-codes. | N/A |
| **3** | `python -m src.main prepare-locations` | Dissolves GN boundaries into location polygons and computes interior search coordinates and radii. | N/A |
| **4** | `python -m src.main collect` | Harvests candidate SMEs from Google Places API (New) & OpenStreetMap Overpass API. | `--dry-run` (Preview plan)<br>`--yes` / `-y` (Auto-confirm)<br>`--town-id T001` (Filter location)<br>`--category Accommodation` (Filter category)<br>`--no-resume` (Bypass cache) |
| **5** | `python -m src.main process` | Runs spatial point-in-polygon classification, 2km/5km competitor counting, bus distance, & main road distance. | N/A |
| **6** | `python -m src.main validate-data` | Runs data quality cleaning rules, produces JSON report, and automatically executes `aggregate-baseline`. | N/A |
| **7** | `python -m src.main aggregate-baseline` | Aggregates cleaned business records into zone-level baseline profiles (`(Location_ID, SME_Category)`). | N/A |
| **8** | `python -m pytest` | Runs automated test suite (19 unit tests). | `-v` (Verbose) |

---

## 📊 Location-Category Baseline Features Explained

The final stage (`aggregate-baseline`, automatically executed by `validate-data`) outputs `output/location_category_baseline_features.csv`.

Each row represents a specific `(Location_ID, SME_Category)` pair (e.g. `T001__Accommodation`) and contains:

- **Identifiers**: `Feature_Row_ID`, `Location_ID`, `Location_Name`, `District_Name`, `District_PCODE`, `SME_Category`.
- **Quality Classification (`Data_Quality_Flag`)**:
  - `Good`: Count $\ge 10$ businesses in category.
  - `Limited`: Count is $5$ to $9$ businesses.
  - `Insufficient`: Count is $1$ to $4$ (or $0$) businesses.
- **Core Market Features**: `Existing_Business_Count`, `Existing_Business_Density_Per_Km2`, 2km & 5km Competitor means and medians.
- **Accessibility Features**: Mean/median distance to nearest bus station (m) & main road (m), along with coverage rates.
- **Market Signal Features**: Mean/median Google Rating, Google Review Counts, and Total Review Volume.
- **Ecosystem Features**: `Total_Eligible_Tourism_SME_Count`, `Category_Share_In_Location`, `Local_Tourism_Diversity` ($0$ to $5$), and `Location_Data_Coverage_Rate`.

> ⚠️ **Academic Note on Ratings & Reviews**: Google star ratings and review counts are descriptive market-quality signals of existing businesses. They are **not** recommended as direct pre-launch predictive features for a not-yet-existing SME.

---

## 🧪 Automated Testing

To ensure all calculations, spatial predicates, competitor self-exclusions, and 10 validation checks remain accurate:

```bash
python -m pytest -v
```

All 19 tests run in under 3 seconds!
