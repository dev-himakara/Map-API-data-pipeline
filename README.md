# Tourism SME Location Data Collection Pipeline (Sri Lanka)

A robust, reproducible, low-cost data-collection and spatial enrichment pipeline built for undergraduate research on tourism SMEs in Sri Lanka.

This pipeline collects, normalizes, deduplicates, enriches, and validates location data for tourism SMEs across selected towns in Sri Lanka using **Google Places API (New)** and **OpenStreetMap Overpass API**, while strictly controlling API request volume and billing costs.

---

## 1. Features & Design Highlights

* **Cost-Controlled Google Places API (New)**: Uses named field-masking (`places.id`, `places.displayName`, `places.location`, `places.primaryType`, `places.formattedAddress`, `places.rating`, `places.userRatingCount`) via official REST endpoints to prevent accidental expensive field requests (no photos, reviews, or editorial summaries).
* **Zero API Cost Competitor Counting**: Computes competitor counts within 2km and 5km radius completely offline using a `BallTree` with Haversine distance metrics.
* **Town-Level Bus Station Harvesting**: Performs 1 bus station search per town center rather than per-business queries, reducing API requests from $N$ businesses to $T$ towns.
* **Projected Metric Main Road Distances**: Queries OpenStreetMap Overpass API for main roads (`trunk`, `primary`, `secondary`) cached at town level, and computes shortest spatial distance using Shapely and Sri Lanka Projected Metric Coordinate Reference System (`EPSG:5235` / SLD99).
* **Local HTTP Response Caching & Safe Resume**: Automatically caches raw JSON responses under `cache/google_places/` and `cache/osm_roads/`. Interrupted collection runs can be resumed (`--resume`) with **0 duplicate API calls**.
* **Dry-Run & Cost Preview**: `--dry-run` calculates and displays exact API request counts, selected town totals, and pricing warnings prior to execution.
* **Automated Data Quality & Review Queue**: Flags potential non-tourism businesses (e.g. banks, pharmacies, schools, hospitals), duplicate names in the same town, out-of-radius entries, and missing attributes for human verification in `output/review_queue.csv`.

---

## 2. Project Structure

```
tourism_sme_collector/
│
├── README.md                          # Pipeline documentation & setup guide
├── requirements.txt                    # Pinned Python dependencies
├── .env.example                       # API key environment template
├── .gitignore                         # Secret, cache, output, and log exclusion rules
│
├── config/
│   ├── settings.yaml                  # Global parameters (radii, keywords, retries, CRS)
│   ├── field_masks.py                 # Google Places API (New) field mask constants
│   └── category_mapping.yaml          # Category codes and Google type mappings
│
├── input/
│   ├── town_sampling_frame.csv        # Controlled research sampling frame of towns
│   └── category_queries.csv           # 5 broad tourism SME categories & search queries
│
├── cache/                             # Local HTTP cache (Git ignored)
│   ├── google_places/                 # {town_id}/{category}/raw_nearby_response.json
│   └── osm_roads/                     # {town_id}/overpass_roads.json
│
├── output/                            # Output CSVs and quality report (Git ignored)
│   ├── location_level_sme_cases_raw.csv
│   ├── location_level_sme_cases_cleaned.csv
│   ├── bus_stations_raw.csv
│   ├── review_queue.csv
│   ├── collection_log.csv
│   └── data_quality_report.json
│
├── logs/
│   └── collection.log                 # Detailed execution and API logs
│
├── src/
│   ├── main.py                        # Typer CLI application entry point
│   ├── config_loader.py               # YAML & environment variable validation parser
│   ├── google_places_client.py        # REST client for Google Places API (New)
│   ├── overpass_client.py             # REST client for OSM Overpass API
│   ├── cache_manager.py               # Local JSON response cache manager
│   ├── data_normalizer.py             # Parses raw API responses into unified schema
│   ├── competitor_calculator.py       # BallTree Haversine competitor count engine
│   ├── road_distance_calculator.py    # Shapely + EPSG:5235 metric road distance engine
│   ├── validator.py                   # Global deduplication & review queue builder
│   ├── report_generator.py            # Generates quality metrics JSON & collection log
│   └── utils.py                       # Logging, Haversine formula & Case_ID formatting
│
└── tests/                             # Pytest test suite
    ├── test_haversine.py              # Haversine distance unit tests
    ├── test_deduplication.py          # Global Place ID deduplication tests
    ├── test_competitor_counts.py      # BallTree competitor radius tests
    └── test_category_mapping.py       # Keyword exclusion & config loader tests
```

---

## 3. Environment Setup & Windows Instructions

### Prerequisites
* Windows 10/11
* Python 3.9+ installed and added to Windows `PATH`.

### Step 1: Clone or Download Repository
Open PowerShell or Command Prompt:
```bash
cd "e:\Projects\Map Api Data collect"
```

### Step 2: Create Virtual Environment
```bash
python -m venv .venv
```

Activate virtual environment:
* **PowerShell**:
  ```powershell
  \.venv\Scripts\Activate.ps1
  ```
* **Command Prompt**:
  ```cmd
  \.venv\Scripts\activate.bat
  ```

### Step 3: Install Dependencies
```bash
pip install --upgrade pip
pip install -r requirements.txt
```

---

## 4. API Key Security & Google Cloud Setup

1. Go to [Google Cloud Console](https://console.cloud.google.com/).
2. Create a new project for your research.
3. Enable **Places API (New)** (API & Services > Library > Places API (New)).
4. Create an API Key (API & Services > Credentials > Create Credentials > API Key).
5. **Set API Key Restrictions** (CRITICAL SECURITY STEP):
   * Under **API restrictions**, select **Restrict key**.
   * Check **Places API (New)** ONLY. Save restrictions.
6. **Set Quotas and Billing Budget Alerts**:
   * Set a daily quota cap (e.g. 200 requests/day) in Google Cloud Console under Places API (New) Quotas.
   * Set up a $1.00 billing alert to ensure zero unexpected charges.
7. **Set Local Environment File**:
   Copy `.env.example` to `.env`:
   ```bash
   copy .env.example .env
   ```
   Open `.env` and insert your key:
   ```env
   GOOGLE_MAPS_API_KEY=AIzaSy...your_actual_key_here
   ```
   > **Note**: `.env` is listed in `.gitignore` and will never be committed to repository control.

---

## 5. Required CLI Commands & Workflow

### 1. Validate Input CSVs
Verifies `town_sampling_frame.csv` and `category_queries.csv` structure, coordinate bounds, and settings.
```bash
python -m src.main validate-inputs
```

### 2. Preview Collection Plan (Dry-Run Mode)
Calculates planned API requests, town counts, enabled category totals, and pricing warnings without making any network calls:
```bash
python -m src.main collect --dry-run
```

### 3. Test-Run on Single Town / Category
Run a test harvest for one town (e.g. `T001` - Hikkaduwa) and category (`Accommodation`):
```bash
python -m src.main collect --town-id T001 --category Accommodation --yes
```

### 4. Full Live Collection Run
Harvests data for all selected towns ($Selected = Yes$) and enabled categories ($Enabled = Yes$):
```bash
python -m src.main collect --yes
```

### 5. Resume Interrupted Run Safely
Skips any request already cached locally in `cache/`:
```bash
python -m src.main collect --resume --yes
```

### 6. Process Cache into Feature-Enriched Raw Dataset
Normalizes raw JSON responses, removes duplicate Place IDs globally, formats Case IDs (`GAL-HIK-ACC-001`), computes 2km/5km competitor counts via BallTree, maps nearest bus station distance, and calculates distance to nearest main road:
```bash
python -m src.main process
```

### 7. Run Data Cleaning & Quality Audit
Runs verification rules, flags review items to `output/review_queue.csv`, creates cleaned CSV `output/location_level_sme_cases_cleaned.csv`, and generates audit report `output/data_quality_report.json`:
```bash
python -m src.main validate-data
```

### 8. Run Automated Test Suite
```bash
pytest -v
```

---

## 6. API Cost Formula & Efficiency Design

### Formula
$$\text{Max API Requests} = (\text{Selected Towns} \times \text{Enabled Categories}) + (\text{Selected Towns} \times 1 \text{ Bus Station Query})$$

For **15 selected towns** and **5 enabled SME categories**:
$$\text{Max Requests} = (15 \times 5) + 15 = 90 \text{ API calls total}$$

### Why Per-Business API Calls are Avoided
1. **Competitor Counts**: Traditional approaches make a Place Details or Nearby Search call for every business found ($N$ calls). This pipeline computes competitor density globally across harvested coordinates using `scikit-learn` `BallTree` offline.
2. **Bus Stations**: Harvested once per town center. Distances from businesses to bus stations are derived using Haversine distance calculations.
3. **Main Roads**: Road geometries are queried once per town from OpenStreetMap Overpass API (free, open source), with metric shortest distance calculated using Shapely and Sri Lanka Grid `EPSG:5235`.

---

## 7. Expected Output Schema & Academic Provenance

### `output/location_level_sme_cases_raw.csv` Columns
* `Case_ID`: `{DistrictCode}-{TownCode}-{CategoryCode}-{SeqNum}` (e.g. `GAL-HIK-ACC-001`)
* `Collection_Run_ID`: Unique run timestamp identifier
* `Collection_Date`: YYYY-MM-DD
* `District`, `Town`, `Town_ID`, `SME_Category`: Controlled sampling frame labels
* `Google_Place_ID`, `Business_Name`, `Formatted_Address`, `Latitude`, `Longitude`
* `Google_Primary_Type`, `Google_Rating`, `Google_Review_Count`
* `Nearest_Bus_Station_Name`, `Nearest_Bus_Station_Place_ID`, `Nearest_Bus_Station_Latitude`, `Nearest_Bus_Station_Longitude`, `Distance_to_Bus_Station_m`
* `Distance_to_Main_Road_m`: Metric shortest distance to OSM trunk, primary, or secondary road
* `Same_Type_Competitor_Count_2km`, `Same_Type_Competitor_Count_5km`
* `Data_Source`: `"Google Places API (New) + OpenStreetMap Overpass API"`
* `Data_Reliability_Rating`: `"Medium"`
* `Validation_Status`, `Collection_Status`, `Notes`

### Data Limitations & Methodology Notes
1. **Digital Listing Bias**: The dataset represents digitally listed tourism SMEs on Google Places API, not a total census of informal or unmapped SMEs.
2. **Straight-Line Distance**: Bus station distances are straight-line Haversine distances, not network driving or walking distances.
3. **Main Road Definition**: Defined strictly as OpenStreetMap ways tagged `highway=trunk`, `highway=primary`, or `highway=secondary`.
4. **Manual Validation**: Records flagged in `output/review_queue.csv` (e.g., non-tourism exclusion keywords like banks or pharmacies, out-of-radius entries, missing ratings) must be reviewed manually before utilizing `location_level_sme_cases_cleaned.csv` for econometrics or machine learning model training.
