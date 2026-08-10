# Tourism SME Location Data Collection & Baseline Aggregation Pipeline

A robust, reproducible, and beginner-friendly data collection, spatial enrichment, feature engineering, and baseline aggregation pipeline built for research on **Tourism Small and Medium Enterprises (SMEs)** in Sri Lanka.

This pipeline integrates official Grama Niladhari (GN) division administrative boundaries (HDX COD-AB Admin Level 4) from the Survey Department of Sri Lanka to discover, normalize, spatially classify, enrich, and aggregate business records into a **4-tier spatial hierarchy** for **Decision Support Systems (DSS)**, machine learning model training, and econometrics research.

---

## 🏛️ 4-Tier Spatial Hierarchy Architecture

$$\text{Destination\_Theme} \longrightarrow \text{District} \longrightarrow \text{GN\_Cluster (Location\_ID)} \longrightarrow \text{GN\_Division (Sub-Zone)} \longrightarrow \text{Business / POI}$$

1. **Destination_Theme**: Regional tourism zone classification (*Coastal, Hill_Country, Heritage, Urban, Emerging*).
2. **District**: Administrative District (*Matara, Galle, Kandy, etc.*).
3. **GN_Cluster (Location_ID)**: Primary tourism destination cluster (*e.g., Mirissa `T001`, Hikkaduwa `T002`*).
4. **GN_Division (Sub-Zone)**: Authoritative Grama Niladhari division administrative sub-zone (*e.g., Mirissa Udupila `LK3239180`*).
5. **Business / POI**: Focal SME business or permanent OpenStreetMap tourist attraction point.

> 💡 **Single Source of Truth**: [`input/town_sampling_frame.csv`](file:///e:/Projects/Map%20Api%20Data%20collect/input/town_sampling_frame.csv) is the single source of truth. The sub-zone configuration is derived 100% in-memory against `lka_admin4.geojson` with zero manual config overhead.

---

## 💡 Pipeline Execution Workflow

```mermaid
flowchart TD
    Step1["1. validate-inputs & validate-boundaries\n(Validate input CSVs & ADM4 boundary GeoJSON)"] --> Step2["2. prepare-locations\n(Generate dissolved polygons & search grid radiuses)"]
    Step2 --> Step3["3. collect\n(Query Google Places API for focal SMEs)"]
    Step3 --> Step4["4. process & validate-data\n(Deduplicate, compute competitor counts, & clean cases)"]
    Step4 --> Step5["5. enrich-osm-poi\n(Harvest OSM POIs & compute 6 group-level features across 3 radii)"]
    Step5 --> Step6["6. process-gn-subzones\n(Assign 4-tier GN hierarchy, export master CSVs, & run 11-check validation suite)"]
    Step6 --> Step7["7. aggregate-baseline & export-geojson (Optional)\n(Build category baseline grid & export GIS GeoJSON)"]
```

---

## 🚀 Data Pipeline CLI Command Reference

Run commands from the project root directory using `python -m src.main <command-name>`:

| Execution Order | Exact CLI Command | Description & Role in Pipeline | Useful Flags / Options |
|---|---|---|---|
| **Step 1** | `python -m src.main validate-inputs` | Validates schema of `town_sampling_frame.csv` and `category_queries.csv`. | N/A |
| **Step 2** | `python -m src.main validate-boundaries` | Validates ADM4 boundary shapefile/GeoJSON, CRS projection (`EPSG:5234`), and mapped P-codes. | N/A |
| **Step 3** | `python -m src.main prepare-locations` | Dissolves GN boundaries into location polygons and computes interior search coordinates and radiuses. | N/A |
| **Step 4** | `python -m src.main collect` | Harvests candidate SMEs from Google Places API (New) across canonical categories. | `--dry-run` (Preview plan)<br>`--yes` / `-y` (Auto-confirm)<br>`--town-id T001` (Filter location)<br>`--category Accommodation` (Filter category) |
| **Step 5** | `python -m src.main process` | Runs spatial point-in-polygon classification, 2km/5km competitor counting, bus distance, & main road distance. | N/A |
| **Step 6** | `python -m src.main validate-data` | Runs data quality cleaning rules, produces JSON report, and creates `location_level_sme_cases_cleaned.csv`. | N/A |
| **Step 7** | `python -m src.main enrich-osm-poi` | Harvests OSM POIs, computes 6 group-level features across 3 radii (`Coastal_Asset`, `Nature_Asset`, `Cultural_Attraction`, `Tourism_Activity`, `Transport_Access`, `Visitor_Amenity`), and auto-triggers `process-gn-subzones`. | `--force-refresh` (Bypass OSM cache) |
| **Step 8** | `python -m src.main process-gn-subzones` | **Master Output Generator**: Spatially assigns businesses/POIs to GN divisions, computes GN division & cluster level profiles, exports versioned datasets, and runs the 11-check validation suite. | `--locations T001` (Filter location) |
| **Step 9** *(Optional)* | `python -m src.main aggregate-baseline` | Aggregates cleaned business records into location-category baseline profiles (`(Location_ID, SME_Category)`). | N/A |
| **Step 10** *(Optional)* | `python -m src.main export-geojson` | Exports unified GeoJSON spatial datasets for GIS mapping software (QGIS, ArcGIS, Mapbox). | N/A |

---

## 🎯 The Five Canonical SME Categories

1. **Accommodation**: Hotels, guest houses, resorts, homestays, hostels, villas.
2. **Food_Beverage**: Restaurants, cafes, bakeries, juice bars, beach clubs.
3. **Activity_Tour**: Tour operators, travel agencies, surf schools, diving centers, boat tours.
4. **Wellness**: Spas, ayurvedic centers, massage centers, yoga retreats.
5. **Retail_Handicrafts**: Souvenir shops, handicraft stores, gem shops, tea shops, spice shops.

---

## 📁 Generated Output Artifacts (`output/`)

All output files are streamlined for **data analysis**, **machine learning model training**, and **Decision Support Systems (DSS)**:

| File Name | Format | Primary Purpose & Contents Included |
|---|---|---|
| [`business_level_gn_subzone_enriched_dataset.csv`](file:///e:/Projects/Map%20Api%20Data%20collect/output/business_level_gn_subzone_enriched_dataset.csv) | CSV | **Primary ML Model Training Dataset** (47 features): 4-tier spatial hierarchy, GPS coordinates, `Location_Type`, `Tourism_Tier`, `Tourism_Demand_Score`, Google rating & review counts, 2km/5km competitor density, bus & main road distance, transport hub access, 5 POI asset groups (distance, counts within 2km/5km, diversity), and assignment status flags. |
| [`osm_tourism_poi_gn_subzone_master.csv`](file:///e:/Projects/Map%20Api%20Data%20collect/output/osm_tourism_poi_gn_subzone_master.csv) | CSV | **Master Permanent POI Dataset** (20 features): Verified tourist attractions, natural assets, cultural landmarks, transport hubs, amenities, 4-tier spatial hierarchy, and OpenStreetMap ODbL 1.0 attribution. |
| [`gn_division_profile_lookup.csv`](file:///e:/Projects/Map%20Api%20Data%20collect/output/gn_division_profile_lookup.csv) | CSV | **Sub-Zone DSS Lookup Table** (21 features): Aggregated supply volume, competitor counts, business density per km², POI density, attraction count & diversity, amenity count, accessibility profile, and exact area in km² per GN division and category. |
| [`gn_cluster_profile_lookup.csv`](file:///e:/Projects/Map%20Api%20Data%20collect/output/gn_cluster_profile_lookup.csv) | CSV | **Cluster-Level Fallback DSS Lookup Table** (16 features): Destination-level aggregated fallback profiles for sparse sub-zones. |
| [`gn_cluster_subzone_registry.csv`](file:///e:/Projects/Map%20Api%20Data%20collect/output/gn_cluster_subzone_registry.csv) | CSV | **Spatial Audit Registry** (13 features): Authoritative mapping of active GN divisions to parent clusters, districts, and provinces with boundary versioning. |
| [`gn_subzone_pipeline_run_summary.md`](file:///e:/Projects/Map%20Api%20Data%20collect/output/gn_subzone_pipeline_run_summary.md) | Markdown | Summary report detailing PIP assignment statistics and 11-rule validation results. |
| [`tourism_sme_poi_unified_spatial_dataset.geojson`](file:///e:/Projects/Map%20Api%20Data%20collect/output/tourism_sme_poi_unified_spatial_dataset.geojson) | GeoJSON | Single unified GIS spatial dataset for QGIS / ArcGIS / Mapbox. |

---

## 📁 Project Directory Structure

```text
Map Api Data collect/
├── README.md                          # Comprehensive pipeline documentation
├── requirements.txt                    # Python dependencies
├── .env.example                       # API key configuration template
│
├── config/
│   ├── settings.yaml                  # Pipeline parameters, CRS (EPSG:5234), & quality thresholds
│   ├── category_mapping.yaml          # Category codes and Google Places primary type mappings
│   ├── osm_poi_taxonomy.yaml          # Standardized 6 group OSM POI taxonomy
│   └── field_masks.py                 # Google Places API field mask specifications
│
├── input/
│   ├── admin_boundaries/              # Official HDX COD-AB ADM4 shapefile & GeoJSON (lka_admin4.geojson)
│   ├── town_sampling_frame.csv        # Single source of truth sampling frame
│   └── category_queries.csv           # Category search templates
│
├── cache/                             # Local HTTP cache (saves API costs)
│   ├── google_places/                 # Cached Google Places API responses
│   └── osm_roads/                     # Cached OpenStreetMap road & POI responses
│
├── output/                            # Main Deliverables Directory
│   ├── business_level_gn_subzone_enriched_dataset.csv     (Primary ML Model Training Dataset)
│   ├── osm_tourism_poi_gn_subzone_master.csv              (Master POI Dataset)
│   ├── gn_division_profile_lookup.csv                     (Sub-Zone DSS Lookup)
│   ├── gn_cluster_profile_lookup.csv                      (Cluster Fallback DSS Lookup)
│   ├── gn_cluster_subzone_registry.csv                    (Spatial Audit Registry)
│   ├── gn_subzone_pipeline_run_summary.md                 (Validation Summary Report)
│   ├── location_level_sme_cases_cleaned.csv               (Cleaned Business Cases)
│   ├── selected_tourism_location_boundaries.geojson        (Dissolved Location Polygons)
│   └── tourism_sme_poi_unified_spatial_dataset.geojson    (Unified GIS File)
│
├── src/
│   ├── main.py                        # Typer CLI entry point
│   ├── gn_subzone_manager.py          # 4-tier spatial hierarchy, PIP assignment, & GN profile engine
│   ├── osm_poi_enricher.py            # OSM POI harvest & 6 group-level feature calculation engine
│   ├── boundary_loader.py             # ADM4 boundary loader & search grid generator
│   ├── config_loader.py               # YAML configuration & environment validator
│   ├── google_places_client.py        # REST client for Google Places API (New)
│   ├── overpass_client.py             # REST client for OSM Overpass API
│   ├── osm_harvest_client.py          # Cached OSM POI harvest client
│   ├── competitor_calculator.py       # BallTree Haversine competitor count engine (Self-excluding)
│   ├── road_distance_calculator.py    # Metric road distance engine (Shapely + EPSG:5234)
│   ├── validator.py                   # Point-in-polygon spatial classification engine
│   └── geojson_exporter.py            # GIS GeoJSON export engine
│
└── tests/                             # Pytest automated test suite (19 unit tests)
```

---

## 🧪 Automated Testing

To run the complete unit test suite across spatial predicates, boundary dissolving, and competitor counting:

```bash
python -m pytest
```

All 19 tests execute in under 3 seconds!
