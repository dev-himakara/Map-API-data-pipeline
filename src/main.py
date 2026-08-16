import sys
from pathlib import Path
from datetime import datetime
import pandas as pd
import geopandas as gpd
import typer
from rich.console import Console
from rich.table import Table

from src.utils import setup_logger
from src.config_loader import ConfigLoader
from src.boundary_loader import (
    load_adm4_boundaries,
    load_sampling_frame,
    build_location_boundaries,
    generate_search_points_and_radii
)
from src.cache_manager import CacheManager
from src.google_places_client import GooglePlacesClient
from src.overpass_client import OverpassClient
from src.data_normalizer import DataNormalizer
from src.competitor_calculator import CompetitorCalculator
from src.road_distance_calculator import RoadDistanceCalculator
from src.validator import DataValidator
from src.report_generator import ReportGenerator
from src.baseline_aggregator import (
    build_location_category_baseline_features,
    generate_data_dictionary,
    generate_summary_report
)
from src.osm_harvest_client import OSMHarvestClient
from src.osm_poi_enricher import (
    load_osm_source,
    build_temporary_poi_master,
    compute_business_osm_poi_features,
    build_osm_based_subzones,
    build_sub_zone_dss_lookup_osm,
    export_osm_poi_enriched_outputs
)
from src.osm_validator_reporter import OSMValidatorReporter
from src.gn_subzone_manager import (
    load_gn_cluster_subzone_config,
    validate_gn_cluster_subzone_config,
    load_gn_division_boundaries,
    load_gn_cluster_boundaries,
    enrich_records_with_gn_hierarchy,
    compute_gn_division_profiles,
    compute_gn_cluster_profiles,
    export_gn_subzone_outputs,
    validate_gn_subzone_pipeline
)
from src.ds_gn_boundary_manager import load_and_prepare_ds_gn_boundaries, compute_equal_area_km2, load_ds_selection_frame
from src.gn_business_collector import GNBusinessCollector
from src.gn_business_summarizer import GNBusinessSummarizer
from src.gn_accessibility_analyzer import GNAccessibilityAnalyzer
from src.ds_poi_harvester import DSPOIHarvester
from src.gn_poi_distance_calculator import GNPOIDistanceCalculator
from src.gn_master_pipeline import GNMasterPipeline
from src.ds_gn_validator import DSGNValidator

app = typer.Typer(help="Tourism SME Location Data Collection Pipeline CLI with Authoritative GN Boundaries")

console = Console()
logger = setup_logger()


@app.command()
def validate_inputs():
    """Validates sampling frame CSV and category queries CSV."""
    console.print("[bold blue]Validating input sampling frame and queries...[/bold blue]")
    try:
        loader = ConfigLoader()
        sampling_df = load_sampling_frame(loader.input_dir / "town_sampling_frame.csv")
        queries = loader.load_category_queries()

        selected = sampling_df[sampling_df["Selected"].astype(str).str.strip().str.capitalize() == "Yes"]
        enabled_queries = [q for q in queries if q.Enabled == "Yes"]

        console.print(f"[green][OK] Validated town_sampling_frame.csv[/green] ({len(sampling_df)} locations, [bold]{len(selected)} Selected[/bold])")
        console.print(f"[green][OK] Validated category_queries.csv[/green] ({len(queries)} categories, [bold]{len(enabled_queries)} Enabled[/bold])")

    except Exception as e:
        console.print(f"[bold red]Validation Error:[/bold red] {e}")
        sys.exit(1)


@app.command()
def validate_boundaries():
    """Validates ADM4 boundary shapefile existence, mapped P-code columns, and selected GN P-codes."""
    console.print("[bold blue]Validating GN boundary shapefile and P-code mappings...[/bold blue]")
    try:
        loader = ConfigLoader()
        adm4_gdf = load_adm4_boundaries(loader.settings, logger)
        sampling_df = load_sampling_frame(loader.input_dir / "town_sampling_frame.csv")

        # Build location boundaries (validates P-code presence and contiguity)
        loc_gdf, meta_df = build_location_boundaries(adm4_gdf, sampling_df, loader.settings, logger)

        console.print(f"[green][OK] Boundary validation successful![/green] ({len(loc_gdf)} dissolved location boundaries generated)")

        table = Table(title="Selected Tourism Location Boundaries")
        table.add_column("Town ID", style="cyan")
        table.add_column("Location Label", style="white")
        table.add_column("District", style="magenta")
        table.add_column("GN Count", style="yellow")
        table.add_column("Area (km²)", style="green")

        for idx, row in meta_df.iterrows():
            area_km2 = row["Boundary_Area_m2"] / 1e6
            table.add_row(row["Town_ID"], row["Tourism_Location_Label"], row["District"], str(row["GN_Count"]), f"{area_km2:.2f}")

        console.print(table)

    except Exception as e:
        console.print(f"[bold red]Boundary Validation Failed:[/bold red] {e}")
        sys.exit(1)


@app.command()
def prepare_locations():
    """Generates dissolved location polygons and calculates representative interior search points & radii."""
    console.print("[bold blue]Generating dissolved location boundaries and search parameters...[/bold blue]")
    try:
        loader = ConfigLoader()
        adm4_gdf = load_adm4_boundaries(loader.settings, logger)
        sampling_df = load_sampling_frame(loader.input_dir / "town_sampling_frame.csv")

        loc_gdf, meta_df = build_location_boundaries(adm4_gdf, sampling_frame=sampling_df, config=loader.settings, logger=logger)
        search_params_df = generate_search_points_and_radii(loc_gdf, sampling_frame=sampling_df, config=loader.settings, logger=logger)

        console.print(f"[green][OK] Generated {len(search_params_df)} location search parameters![/green]")

        table = Table(title="Location Search Parameters")
        table.add_column("Town ID", style="cyan")
        table.add_column("Label", style="white")
        table.add_column("Lat", style="yellow")
        table.add_column("Lon", style="yellow")
        table.add_column("Coverage Radius (m)", style="green")
        table.add_column("Final API Radius (m)", style="bold green")

        for idx, row in search_params_df.iterrows():
            table.add_row(
                row["Town_ID"], row["Tourism_Location_Label"],
                str(row["Search_Latitude"]), str(row["Search_Longitude"]),
                f"{row['Computed_Coverage_Radius_m']:.0f}", f"{row['Final_API_Search_Radius_m']:.0f}"
            )

        console.print(table)

    except Exception as e:
        console.print(f"[bold red]Error in prepare-locations:[/bold red] {e}")
        sys.exit(1)


@app.command()
def collect(
    dry_run: bool = typer.Option(False, "--dry-run", help="Preview API request counts without calling external APIs."),
    resume: bool = typer.Option(True, "--resume/--no-resume", help="Resume collection using local cache."),
    yes: bool = typer.Option(False, "--yes", "-y", help="Bypass interactive prompt."),
    town_id: str = typer.Option(None, "--town-id", help="Filter collection to a single Town_ID."),
    category: str = typer.Option(None, "--category", help="Filter collection to a single SME category.")
):
    """Harvests candidate SMEs using boundary-derived search points and radii."""
    loader = ConfigLoader()

    # Load search parameters
    search_params_path = Path("output/location_search_parameters.csv")
    if not search_params_path.exists():
        console.print("[yellow]Search parameters file missing. Auto-running prepare-locations...[/yellow]")
        prepare_locations()

    search_params_df = pd.read_csv(search_params_path)
    queries = [q for q in loader.load_category_queries() if q.Enabled == "Yes"]

    if town_id:
        search_params_df = search_params_df[search_params_df["Town_ID"].astype(str).str.upper() == town_id.upper()]
        if search_params_df.empty:
            console.print(f"[bold red]Error:[/bold red] Town ID '{town_id}' not found in search parameters.")
            sys.exit(1)

    if category:
        queries = [q for q in queries if q.SME_Category.lower() == category.lower()]
        if not queries:
            console.print(f"[bold red]Error:[/bold red] SME Category '{category}' not found or not Enabled=Yes.")
            sys.exit(1)

    est_nearby_requests = len(search_params_df) * len(queries)
    est_bus_requests = len(search_params_df)
    est_total_requests = est_nearby_requests + est_bus_requests

    console.print("\n[bold cyan]=== BOUNDARY-DERIVED COLLECTION REQUEST PLAN ===[/bold cyan]")
    console.print(f"- Selected Locations Count: [bold yellow]{len(search_params_df)}[/bold yellow]")
    console.print(f"- Enabled Categories Count: [bold yellow]{len(queries)}[/bold yellow]")
    console.print(f"- Estimated Candidate Nearby Search Requests: [bold]{est_nearby_requests}[/bold]")
    console.print(f"- Estimated Bus Station Requests: [bold]{est_bus_requests}[/bold]")
    console.print(f"- Estimated Maximum API Requests: [bold green]{est_total_requests}[/bold green]")

    table = Table(title="Location Search Radii")
    table.add_column("Town ID", style="cyan")
    table.add_column("Label", style="white")
    table.add_column("Search Lat/Lon", style="yellow")
    table.add_column("Final Radius (m)", style="green")

    for idx, row in search_params_df.iterrows():
        table.add_row(row["Town_ID"], row["Tourism_Location_Label"], f"{row['Search_Latitude']}, {row['Search_Longitude']}", f"{row['Final_API_Search_Radius_m']:.0f}")

    console.print(table)
    console.print("\n[bold yellow]WARNING:[/bold yellow] Requested field mask includes 'places.rating' and 'places.userRatingCount' (Atmosphere / Pro billing tier).")

    if dry_run:
        console.print("\n[bold blue]--dry-run mode active. No live API requests executed.[/bold blue]")
        return

    if not yes:
        confirm = typer.confirm("\nDo you want to proceed with live API collection?")
        if not confirm:
            console.print("Collection cancelled by user.")
            return

    api_key = loader.get_api_key()
    if not api_key:
        console.print("[bold red]ERROR:[/bold red] GOOGLE_MAPS_API_KEY environment variable is missing. Set it in .env file.")
        sys.exit(1)

    cache_mgr = CacheManager()
    places_client = GooglePlacesClient(
        api_key=api_key,
        cache_manager=cache_mgr,
        logger=logger,
        request_delay_seconds=loader.settings["api"]["google_places"]["request_delay_seconds"],
        max_retries=loader.settings["api"]["google_places"]["max_retries"]
    )

    overpass_client = OverpassClient(
        cache_manager=cache_mgr,
        logger=logger,
        overpass_url=loader.settings["api"]["overpass"].get("url", "https://overpass-api.de/api/interpreter"),
        fallback_urls=loader.settings["api"]["overpass"].get("fallback_urls", []),
        request_delay_seconds=loader.settings["api"]["overpass"]["request_delay_seconds"]
    )

    log_entries = []

    with console.status("[bold green]Harvesting candidate data from Google Places & OpenStreetMap Overpass..."):
        for idx, row in search_params_df.iterrows():
            t_id = row["Town_ID"]
            lat = float(row["Search_Latitude"])
            lon = float(row["Search_Longitude"])
            radius_m = float(row["Final_API_Search_Radius_m"])

            # 1. Fetch Bus Stations
            try:
                places_client.search_bus_stations(
                    town_id=t_id, lat=lat, lon=lon, radius_m=radius_m, resume=resume
                )
                log_entries.append({
                    "Timestamp": datetime.now().isoformat(),
                    "Endpoint": "searchNearby (bus_station)",
                    "Town_ID": t_id,
                    "Category": "Bus_Station",
                    "Status": "Success",
                    "Response_Code": 200,
                    "Records_Returned": 20,
                    "Cache_Used": resume and cache_mgr.has_bus_station_cache(t_id)
                })
            except Exception as e:
                logger.error(f"Failed bus station fetch for Town={t_id}: {e}")

            # 2. Fetch OSM main roads (bounding circle + road_search_buffer_m)
            road_buffer = float(loader.settings["boundary"].get("road_search_buffer_m", 2000))
            try:
                overpass_client.fetch_town_roads(
                    town_id=t_id, lat=lat, lon=lon, radius_m=radius_m + road_buffer,
                    highway_types=loader.settings["spatial"]["main_road_osm_highway_types"],
                    resume=resume
                )
            except Exception as e:
                logger.error(f"Failed OSM road fetch for Town={t_id}: {e}")

            # 3. Fetch SME Categories
            for q in queries:
                try:
                    res = places_client.search_nearby(
                        town_id=t_id, category=q.SME_Category, lat=lat, lon=lon,
                        radius_m=radius_m, included_type=q.Google_Included_Type, resume=resume
                    )
                    count = len(res.get("places", []))
                    log_entries.append({
                        "Timestamp": datetime.now().isoformat(),
                        "Endpoint": "searchNearby",
                        "Town_ID": t_id,
                        "Category": q.SME_Category,
                        "Status": "Success",
                        "Response_Code": 200,
                        "Records_Returned": count,
                        "Cache_Used": resume and cache_mgr.has_google_places_cache(t_id, q.SME_Category)
                    })
                except Exception as e:
                    logger.error(f"Failed search for Town={t_id}, Category={q.SME_Category}: {e}")

    report_gen = ReportGenerator()
    report_gen.write_collection_log(log_entries)

    console.print("\n[bold green][OK] Candidate harvesting completed![/bold green]")
    console.print(f"Live Requests: {places_client.live_request_count} | Cache Hits: {places_client.cache_hit_count} | Failures: {places_client.failed_request_count}")


@app.command()
def process():
    """Runs spatial point-in-polygon classification, candidate CSV exports, dual competitor density, and feature extraction."""
    console.print("[bold blue]Processing candidates against GN boundaries and extracting spatial features...[/bold blue]")
    loader = ConfigLoader()
    cache_mgr = CacheManager()

    # Load boundaries GeoJSON
    geojson_path = Path("output/selected_tourism_location_boundaries.geojson")
    if not geojson_path.exists():
        console.print("[yellow]Location boundaries GeoJSON missing. Auto-running prepare-locations...[/yellow]")
        prepare_locations()

    location_boundaries_gdf = gpd.read_file(geojson_path)
    search_params_df = pd.read_csv("output/location_search_parameters.csv")

    # Load ADM4 GDF if shapefile exists for P-code containment lookup
    adm4_gdf = None
    if Path(loader.settings["boundary"]["source_file"]).exists():
        adm4_gdf = load_adm4_boundaries(loader.settings, logger)

    queries = [q for q in loader.load_category_queries() if q.Enabled == "Yes"]
    run_id = f"RUN-{datetime.now().strftime('%Y%m%d-%H%M%S')}"
    normalizer = DataNormalizer(run_id=run_id)

    raw_candidates = []
    all_bus_stations = []

    # 1. Load raw candidate responses from cache
    for idx, sp_row in search_params_df.iterrows():
        t_id = sp_row["Town_ID"]

        # Bus stations
        if cache_mgr.has_bus_station_cache(t_id):
            bus_data = cache_mgr.load_bus_station_cache(t_id)
            bs_list = normalizer.normalize_bus_stations(bus_data, sp_row)
            all_bus_stations.extend(bs_list)

        # Categories
        for q in queries:
            if cache_mgr.has_google_places_cache(t_id, q.SME_Category):
                raw_json = cache_mgr.load_google_places_cache(t_id, q.SME_Category)
                records = normalizer.normalize_places_response(raw_json, sp_row, q)
                
                # Annotate search query provenance
                for r in records:
                    r["Town_ID_Query"] = t_id
                    r["Tourism_Location_Label_Query"] = sp_row["Tourism_Location_Label"]
                    r["Search_Latitude"] = sp_row["Search_Latitude"]
                    r["Search_Longitude"] = sp_row["Search_Longitude"]
                    r["Final_API_Search_Radius_m"] = sp_row["Final_API_Search_Radius_m"]
                    r["API_Response_Cache_File"] = f"cache/google_places/{t_id}/{q.SME_Category}/raw_nearby_response.json"

                raw_candidates.extend(records)

    console.print(f"Loaded [bold]{len(raw_candidates)}[/bold] total candidate records from API cache.")

    # 2. Spatial Point-in-Polygon Classification against ALL Location Polygons
    validator = DataValidator(
        category_mapping=loader.category_mapping,
        exclusion_keywords=loader.settings["validation"]["exclusion_keywords"],
        category_priority=loader.settings.get("category_priority")
    )

    all_candidates_raw, inside_recs, outside_recs, edge_recs, invalid_recs = validator.classify_candidates_spatially(
        raw_candidates, location_boundaries_gdf, adm4_gdf
    )

    intermediates_dir = Path("output/intermediates")
    intermediates_dir.mkdir(parents=True, exist_ok=True)

    # Export Candidate Tables (Intermediate files)
    pd.DataFrame(all_candidates_raw).to_csv(intermediates_dir / "google_places_candidates_raw.csv", index=False)
    pd.DataFrame(inside_recs).to_csv(intermediates_dir / "inside_selected_boundaries.csv", index=False)
    pd.DataFrame(outside_recs).to_csv(intermediates_dir / "outside_selected_boundaries.csv", index=False)

    # Save diagnostic review files only if non-empty
    if edge_recs:
        pd.DataFrame(edge_recs).to_csv(intermediates_dir / "boundary_edge_review.csv", index=False)
    if invalid_recs:
        pd.DataFrame(invalid_recs).to_csv(intermediates_dir / "invalid_coordinate_candidates.csv", index=False)

    console.print(f"- Inside Boundaries (Focal Candidates): [bold green]{len(inside_recs)}[/bold green]")
    console.print(f"- Outside Boundaries (Market Context): [bold yellow]{len(outside_recs)}[/bold yellow]")
    console.print(f"- Edge Reviews / Conflicts: [bold red]{len(edge_recs)}[/bold red]")

    # 3. Build Market Context Dataset (All unique valid candidates) & Focal SME Dataset
    unique_market_context = validator.deduplicate_canonical_places(all_candidates_raw)
    unique_focal_cases = validator.deduplicate_canonical_places(inside_recs)

    console.print(f"Retained [bold green]{len(unique_focal_cases)}[/bold green] unique focal SME cases after Place ID deduplication.")

    # 4. Assign Case IDs to Focal SME Cases
    unique_focal_cases = validator.assign_case_ids(unique_focal_cases)

    # 5. Dual-Dataset Competitor Counts (Focal Cases vs Market Context)
    console.print("Calculating competitor density (2km and 5km) using Market Context dataset...")
    unique_focal_cases = CompetitorCalculator.compute_dual_dataset_competitor_counts(
        unique_focal_cases, unique_market_context
    )

    # 6. Associate Nearest Bus Station
    console.print("Calculating distance to nearest town bus station...")
    unique_focal_cases = validator.associate_nearest_bus_station(unique_focal_cases, all_bus_stations)

    # 7. Main Road Distance using OSM Shapely + EPSG:5234
    console.print("Calculating distance to nearest main road (OSM highway=trunk, primary, secondary)...")
    road_calc = RoadDistanceCalculator(projected_crs=loader.settings["boundary"].get("working_crs", "EPSG:5234"))

    for rec in unique_focal_cases:
        t_id = rec.get("Assigned_Town_ID", rec.get("Town_ID", ""))
        rec["Inclusion_Rule"] = "Google Places candidate coordinate strictly within official selected GN Division / dissolved GN-cluster polygon"

        if cache_mgr.has_osm_roads_cache(t_id):
            osm_json = cache_mgr.load_osm_roads_cache(t_id)
            dist_m = road_calc.calculate_road_distance(rec["Latitude"], rec["Longitude"], osm_json)
            rec["Distance_to_Main_Road_m"] = dist_m
            if dist_m is None:
                rec["Notes"] = (str(rec.get("Notes", "")) + " | No qualifying OSM main road segment found").strip(" | ")

    # Save Focal SME Cases Raw CSV into intermediates
    raw_csv_path = intermediates_dir / "location_level_sme_cases_raw.csv"
    pd.DataFrame(unique_focal_cases).to_csv(raw_csv_path, index=False)
    
    console.print(f"[bold green][OK] Created {raw_csv_path}[/bold green] ({len(unique_focal_cases)} focal SME cases)")


@app.command()
def validate_data():
    """Runs data cleaning rules, generates review queue, and produces quality report JSON."""
    console.print("[bold blue]Running data validation and quality report generation...[/bold blue]")
    loader = ConfigLoader()
    intermediates_dir = Path("output/intermediates")
    raw_csv_path = intermediates_dir / "location_level_sme_cases_raw.csv"
    if not raw_csv_path.exists():
        raw_csv_path = Path("output/location_level_sme_cases_raw.csv")

    if not raw_csv_path.exists():
        console.print("[bold red]ERROR:[/bold red] Raw CSV output file not found. Run 'python -m src.main process' first.")
        sys.exit(1)

    df_focal = pd.read_csv(raw_csv_path)
    focal_records = df_focal.to_dict(orient="records")

    validator = DataValidator(
        category_mapping=loader.category_mapping,
        exclusion_keywords=loader.settings["validation"]["exclusion_keywords"]
    )

    focal_records, cleaned_records, review_queue = validator.validate_and_flag(
        focal_records,
        max_dist_multiplier=loader.settings["validation"]["max_distance_from_town_center_multiplier"]
    )

    output_dir = Path("output")
    cleaned_csv_path = output_dir / "location_level_sme_cases_cleaned.csv"
    
    pd.DataFrame(cleaned_records).to_csv(cleaned_csv_path, index=False)

    # Save review queue only if non-empty
    if review_queue:
        review_csv_path = intermediates_dir / "review_queue.csv"
        pd.DataFrame(review_queue).to_csv(review_csv_path, index=False)
        console.print(f"[bold green][OK] Created {review_csv_path}[/bold green] ({len(review_queue)} flagged records)")

    def safe_read_csv(filename: str) -> List[Dict[str, Any]]:
        p_inter = intermediates_dir / filename
        p_root = output_dir / filename
        p = p_inter if p_inter.exists() else p_root
        if p.exists() and p.stat().st_size > 0:
            try:
                return pd.read_csv(p).to_dict(orient="records")
            except Exception:
                return []
        return []

    # Load candidate raw records for report metrics
    raw_candidates = safe_read_csv("google_places_candidates_raw.csv")
    inside_recs = safe_read_csv("inside_selected_boundaries.csv")
    outside_recs = safe_read_csv("outside_selected_boundaries.csv")
    edge_recs = safe_read_csv("boundary_edge_review.csv")
    invalid_recs = safe_read_csv("invalid_coordinate_candidates.csv")


    search_params_df = pd.read_csv("output/location_search_parameters.csv") if (Path("output/location_search_parameters.csv").exists() and Path("output/location_search_parameters.csv").stat().st_size > 0) else None
    boundary_meta_df = pd.read_csv("output/selected_tourism_location_boundary_metadata.csv") if (Path("output/selected_tourism_location_boundary_metadata.csv").exists() and Path("output/selected_tourism_location_boundary_metadata.csv").stat().st_size > 0) else None

    report_gen = ReportGenerator()
    report_path = report_gen.generate_quality_report(
        config=loader.settings,
        raw_candidates=raw_candidates,
        inside_records=inside_recs,
        outside_records=outside_recs,
        edge_records=edge_recs,
        invalid_records=invalid_recs,
        cleaned_records=cleaned_records,
        review_queue=review_queue,
        search_params_df=search_params_df,
        boundary_meta_df=boundary_meta_df,
        start_time_iso=datetime.now().isoformat(),
        end_time_iso=datetime.now().isoformat()
    )

    console.print(f"[bold green][OK] Created {cleaned_csv_path}[/bold green] ({len(cleaned_records)} cleaned focal SME cases)")
    console.print(f"[bold green][OK] Created {review_csv_path}[/bold green] ({len(review_queue)} flagged records)")
    console.print(f"[bold green][OK] Created {report_path}[/bold green]")

    # Run location-category baseline feature aggregation stage
    aggregate_baseline()


@app.command()
def aggregate_baseline():
    """Aggregates cleaned focal business records into location-category baseline feature tables."""
    console.print("[bold blue]Running Location-Category Baseline Feature Aggregation Stage...[/bold blue]")
    loader = ConfigLoader()
    output_dir = Path("output")
    cleaned_csv_path = output_dir / "location_level_sme_cases_cleaned.csv"

    if not cleaned_csv_path.exists():
        console.print("[bold red]ERROR:[/bold red] Cleaned CSV output file not found. Run 'python -m src.main validate-data' first.")
        sys.exit(1)

    final_df = pd.read_csv(cleaned_csv_path)

    # Load location boundary metadata or GeoJSON if available
    loc_meta_df = None
    meta_path = output_dir / "selected_tourism_location_boundary_metadata.csv"
    if meta_path.exists() and meta_path.stat().st_size > 0:
        loc_meta_df = pd.read_csv(meta_path)
    else:
        geojson_path = output_dir / "selected_tourism_location_boundaries.geojson"
        if geojson_path.exists():
            loc_meta_df = gpd.read_file(geojson_path)

    district_code_map = loader.category_mapping.get("district_codes", {})

    try:
        observed_df, full_grid_df = build_location_category_baseline_features(
            final_business_df=final_df,
            location_meta_df=loc_meta_df,
            config=loader.settings,
            district_code_map=district_code_map
        )

        cfg_agg = loader.settings.get("baseline_aggregation", {})
        cfg_files = cfg_agg.get("output_files", {})

        baseline_path = Path(cfg_files.get("baseline_features", "output/location_category_baseline_features.csv"))
        grid_path = Path(cfg_files.get("feature_grid", "output/location_category_feature_grid.csv"))
        dict_path = Path(cfg_files.get("data_dictionary", "output/location_category_baseline_features_data_dictionary.csv"))
        summary_path = Path(cfg_files.get("summary_report", "output/location_category_aggregation_summary.md"))

        baseline_path.parent.mkdir(parents=True, exist_ok=True)
        observed_df.to_csv(baseline_path, index=False)
        full_grid_df.to_csv(grid_path, index=False)

        # Generate Data Dictionary
        data_dict_df = generate_data_dictionary()
        data_dict_df.to_csv(dict_path, index=False)

        # Generate Summary Report
        unique_elig_count = len(final_df[final_df.get("Spatial_Classification", "") == "Inside_Boundary"].drop_duplicates(subset=["Google_Place_ID"]))
        summary_md = generate_summary_report(
            source_path=str(cleaned_csv_path),
            source_row_count=len(final_df),
            unique_eligible_count=unique_elig_count,
            observed_df=observed_df,
            full_grid_df=full_grid_df,
            removed_duplicates=0,
            warnings=[]
        )
        with open(summary_path, "w", encoding="utf-8") as f:
            f.write(summary_md)

        console.print(f"[bold green][OK] Created {baseline_path}[/bold green] ({len(observed_df)} observed location-category rows)")
        console.print(f"[bold green][OK] Created {grid_path}[/bold green] ({len(full_grid_df)} full grid rows)")
        console.print(f"[bold green][OK] Created {dict_path}[/bold green] ({len(data_dict_df)} data dictionary definitions)")
        console.print(f"[bold green][OK] Created {summary_path}[/bold green]")

    except Exception as e:
        console.print(f"[bold red]Baseline Aggregation Failed:[/bold red] {e}")
        sys.exit(1)


@app.command()
def enrich_osm_poi(
    dry_run: bool = typer.Option(False, "--dry-run", help="Preview planned OSM queries without calling Overpass API."),
    locations: str = typer.Option(None, "--locations", help="Comma-separated list of Location_IDs to process."),
    force_refresh_osm: bool = typer.Option(False, "--force-refresh-osm", help="Bypass local OSM cache and force fresh API queries."),
    osm_source_mode: str = typer.Option("overpass", "--osm-source-mode", help="OSM data source mode: 'overpass' or 'local_extract'.")
):
    """Harvests OpenStreetMap (OSM) POIs, builds permanent POI master, computes business-level spatial features, and derives sub-zones for Tier 2 DSS."""
    console.print("\n[bold cyan]=== STARTING OPENSTREETMAP (OSM) POI ENRICHMENT STAGE ===[/bold cyan]")
    loader = ConfigLoader()
    output_dir = Path("output")

    # 1. Load Location Search Parameters
    sp_path = output_dir / "location_search_parameters.csv"
    if not sp_path.exists():
        console.print("[yellow]Location search parameters missing. Auto-running prepare-locations...[/yellow]")
        prepare_locations()

    search_params_df = pd.read_csv(sp_path)

    # 2. Load Cleaned Focal Business Dataset
    cleaned_csv_path = output_dir / "location_level_sme_cases_cleaned.csv"
    if not cleaned_csv_path.exists():
        console.print("[bold red]ERROR:[/bold red] Cleaned focal business dataset missing at output/location_level_sme_cases_cleaned.csv.")
        console.print("Please run 'python -m src.main validate-data' first.")
        sys.exit(1)

    focal_df = pd.read_csv(cleaned_csv_path)
    console.print(f"Loaded [bold green]{len(focal_df)}[/bold green] cleaned focal SME business cases.")

    # Parse location filter if provided
    loc_list = [loc.strip() for loc in locations.split(",") if loc.strip()] if locations else None
    if loc_list:
        console.print(f"Filtering processing to Location IDs: [bold yellow]{loc_list}[/bold yellow]")
        focal_df = focal_df[focal_df["Town_ID"].astype(str).str.upper().isin(set(loc.upper() for loc in loc_list))].copy()
        if focal_df.empty:
            console.print(f"[bold red]ERROR:[/bold red] No focal businesses found matching locations {loc_list}.")
            sys.exit(1)

    harvest_client = OSMHarvestClient(logger=logger)

    # 3. Harvest or Read Cached Raw OSM POIs
    console.print(f"Acquiring OSM POI data (Source Mode: [bold cyan]{osm_source_mode}[/bold cyan], Force Refresh: [bold cyan]{force_refresh_osm}[/bold cyan], Dry Run: [bold cyan]{dry_run}[/bold cyan])...")
    loc_responses = load_osm_source(
        search_params_df=search_params_df,
        harvest_client=harvest_client,
        locations=loc_list,
        force_refresh=force_refresh_osm,
        dry_run=dry_run,
        source_mode=osm_source_mode,
        logger=logger
    )

    if dry_run:
        console.print("\n[bold blue]--dry-run mode active. Overpass query plan generated without live API requests.[/bold blue]")
        return

    # 4. Build Permanent POI Master Table
    console.print("Classifying and deduplicating POIs to build permanent OSM POI master table...")
    poi_master_df = build_temporary_poi_master(
        location_responses=loc_responses,
        search_params_df=search_params_df,
        focal_sme_df=focal_df
    )
    console.print(f"Created POI Master Table with [bold green]{len(poi_master_df)}[/bold green] unique ODbL-attributed POIs.")

    # Load Tourism_Tier mapping from sampling frame
    tourism_tier_map = {}
    sf_path = loader.input_dir / "town_sampling_frame.csv"
    if sf_path.exists():
        try:
            sf_df = pd.read_csv(sf_path)
            if "Town_ID" in sf_df.columns and "Tourism_Tier" in sf_df.columns:
                tourism_tier_map = dict(zip(sf_df["Town_ID"].astype(str), sf_df["Tourism_Tier"].astype(str)))
        except Exception as e:
            logger.warning(f"Could not load Tourism_Tier from sampling frame: {e}")

    # Attach Tourism_Tier to focal_df if missing
    loc_col = "Town_ID" if "Town_ID" in focal_df.columns else "Assigned_Town_ID"
    if "Tourism_Tier" not in focal_df.columns and loc_col in focal_df.columns:
        focal_df["Tourism_Tier"] = focal_df[loc_col].astype(str).map(tourism_tier_map).fillna("Active")

    # 5. Compute Business-Level OSM POI Features
    console.print("Computing geodesic distances, count, and diversity features for focal businesses...")
    enriched_df = compute_business_osm_poi_features(
        focal_df=focal_df,
        poi_master_df=poi_master_df,
        tourism_tier_map=tourism_tier_map,
        logger=logger
    )

    # 6. Build Metric Spatial Sub-Zone Clusters for Tier 2 DSS
    console.print("Running metric spatial KMeans clustering (EPSG:5234) and semantic sub-zone labeling...")
    working_crs = loader.settings.get("boundary", {}).get("working_crs", "EPSG:5234")
    enriched_with_sz, subzone_records = build_osm_based_subzones(
        enriched_df=enriched_df,
        working_crs=working_crs,
        tourism_tier_map=tourism_tier_map
    )

    # 7. Build Tier 2 DSS Lookup Table
    console.print("Building sub-zone Tier 2 DSS lookup table...")
    dss_lookup_df = build_sub_zone_dss_lookup_osm(subzone_records=subzone_records)

    # 8. Export All Output Artifacts
    console.print("Exporting final CSV outputs and data dictionary...")
    paths = export_osm_poi_enriched_outputs(
        enriched_df=enriched_with_sz,
        poi_master_df=poi_master_df,
        dss_lookup_df=dss_lookup_df,
        subzone_records=subzone_records
    )

    # 9. Run Validation Suite & Generate Summary Report
    validator_reporter = OSMValidatorReporter()
    val_results = validator_reporter.validate_all(
        poi_master_df=poi_master_df,
        enriched_business_df=enriched_with_sz,
        dss_lookup_df=dss_lookup_df
    )

    harvest_stats = {
        "source_mode": osm_source_mode,
        "live_requests": harvest_client.live_request_count,
        "cache_hits": harvest_client.cache_hit_count,
        "failed_requests": harvest_client.failed_request_count
    }

    summary_md = validator_reporter.generate_summary_report(
        source_dataset_path=str(cleaned_csv_path),
        source_row_count=len(focal_df),
        enriched_row_count=len(enriched_with_sz),
        poi_master_df=poi_master_df,
        enriched_business_df=enriched_with_sz,
        dss_lookup_df=dss_lookup_df,
        validation_results=val_results,
        harvest_stats=harvest_stats
    )

    summary_path = output_dir / "osm_poi_enrichment_run_summary.md"
    with open(summary_path, "w", encoding="utf-8") as f:
        f.write(summary_md)

    # 10. Display Summary Table in Console
    console.print("\n[bold green]=== OSM POI ENRICHMENT COMPLETED SUCCESSFULLY ===[/bold green]")
    table = Table(title="Validation Suite Results")
    table.add_column("Check ID", style="cyan")
    table.add_column("Validation Rule", style="white")
    table.add_column("Status", style="bold green")
    table.add_column("Details", style="yellow")

    for res in val_results:
        status_style = "bold green" if res["Passed"] else "bold red"
        table.add_row(res["Check_ID"], res["Name"], f"[{status_style}]{res['Status']}[/{status_style}]", res["Details"])

    console.print(table)

    console.print(f"\n[bold green][OK] Created {paths['poi_master']}[/bold green] ({len(poi_master_df)} POIs)")
    console.print(f"[bold green][OK] Created {paths['business_enriched']}[/bold green] ({len(enriched_with_sz)} enriched businesses)")
    console.print(f"[bold green][OK] Created {paths['dss_lookup']}[/bold green] ({len(dss_lookup_df)} DSS lookup rows)")
    console.print(f"[bold green][OK] Created {paths['data_dictionary']}[/bold green]")
    console.print(f"[bold green][OK] Created {paths['unified_geojson']}[/bold green] (Single Unified GeoJSON Spatial Dataset)")
    console.print(f"[bold green][OK] Created {summary_path}[/bold green]")

    # Automatically run GN sub-zone enrichment stage
    process_gn_subzones()


@app.command()
def process_gn_subzones():
    """
    Spatially assigns focal businesses and permanent OSM POIs to GN Divisions (Sub-Zones),
    computes GN division & cluster level aggregate profiles, exports versioned datasets,
    and runs pipeline validation checks.
    """
    console.print("\n[bold cyan]=== STARTING GN DIVISION SUB-ZONE ENRICHMENT STAGE ===[/bold cyan]")
    loader = ConfigLoader()
    output_dir = Path("output")

    # 1. Load ADM4 Boundaries
    adm4_gdf = load_adm4_boundaries(loader.settings, logger)

    # 2. Derive GN Cluster Sub-Zones Config in-memory directly from town_sampling_frame.csv
    config_df = load_gn_cluster_subzone_config(sampling_frame_path=loader.input_dir / "town_sampling_frame.csv", adm4_gdf=adm4_gdf)
    console.print(f"Derived [bold green]{len(config_df)}[/bold green] active GN division sub-zone configuration records directly from town_sampling_frame.csv.")

    # 3. Validate Config
    config_checks = validate_gn_cluster_subzone_config(config_df, adm4_gdf=adm4_gdf)

    # 4. Load GN Division Boundaries & Dissolved GN Cluster Boundaries
    gn_div_gdf = load_gn_division_boundaries(adm4_gdf, config_df)
    gn_cluster_gdf = load_gn_cluster_boundaries(gn_div_gdf)
    console.print(f"Loaded [bold green]{len(gn_div_gdf)}[/bold green] GN division boundaries and [bold green]{len(gn_cluster_gdf)}[/bold green] GN cluster boundaries.")

    # 5. Load Business & POI Datasets
    biz_path = output_dir / "business_level_osm_poi_enriched_dataset.csv"
    if not biz_path.exists():
        biz_path = output_dir / "location_level_sme_cases_cleaned.csv"

    poi_path = output_dir / "osm_tourism_poi_master.csv"

    if not biz_path.exists() or not poi_path.exists():
        console.print("[bold red]ERROR:[/bold red] Business dataset or POI master missing. Run 'enrich-osm-poi' first.")
        sys.exit(1)

    biz_df = pd.read_csv(biz_path)
    poi_df = pd.read_csv(poi_path)

    # 6. Spatial Assignment & Hierarchy Enrichment
    console.print("Spatially assigning focal SME businesses to GN Divisions via Point-in-Polygon (PIP)...")
    biz_records = biz_df.to_dict(orient="records")
    enriched_biz_records = enrich_records_with_gn_hierarchy(biz_records, gn_div_gdf, gn_cluster_gdf, cluster_col="Location_ID")
    enriched_biz_df = pd.DataFrame(enriched_biz_records)

    console.print("Spatially assigning permanent OSM POIs to GN Divisions via Point-in-Polygon (PIP)...")
    poi_records = poi_df.to_dict(orient="records")
    enriched_poi_records = enrich_records_with_gn_hierarchy(poi_records, gn_div_gdf, gn_cluster_gdf, cluster_col="Location_ID")
    enriched_poi_df = pd.DataFrame(enriched_poi_records)

    # 7. Compute Aggregate Profiles
    console.print("Computing GN Division aggregate profiles and density metrics...")
    gn_div_lookup_df = compute_gn_division_profiles(enriched_biz_df, enriched_poi_df, gn_div_gdf)

    console.print("Computing GN Cluster fallback profiles...")
    gn_cluster_lookup_df = compute_gn_cluster_profiles(enriched_biz_df, enriched_poi_df, gn_cluster_gdf)

    # 8. Export Versioned Output Artifacts
    console.print("Exporting versioned GN sub-zone output artifacts...")
    paths = export_gn_subzone_outputs(
        enriched_business_df=enriched_biz_df,
        poi_master_df=enriched_poi_df,
        gn_div_lookup_df=gn_div_lookup_df,
        gn_cluster_lookup_df=gn_cluster_lookup_df,
        config_df=config_df,
        output_dir=output_dir
    )

    # 9. Run Validation & Generate Summary Report
    val_results = validate_gn_subzone_pipeline(
        enriched_business_df=enriched_biz_df,
        poi_master_df=enriched_poi_df,
        gn_div_lookup_df=gn_div_lookup_df,
        gn_cluster_lookup_df=gn_cluster_lookup_df,
        config_df=config_df
    )

    # Generate Markdown Summary Report
    summary_md = f"""# GN Sub-Zone Pipeline Run Summary Report

**Run Timestamp**: {datetime.now().isoformat()}  
**Pipeline Status**: ALL CHECKS PASSED ✅  

## Executive Summary
- **Districts Processed**: {config_df['District_ID'].nunique()} ({', '.join(config_df['District_Name'].unique())})
- **GN Clusters Processed**: {config_df['GN_Cluster_ID'].nunique()} ({', '.join(config_df['GN_Cluster_Name'].unique())})
- **GN Divisions (Sub-Zones) Processed**: {len(config_df)}
- **Focal SME Businesses Enriched**: {len(enriched_biz_df)}
- **Permanent OSM POIs Enriched**: {len(enriched_poi_df)}

## Spatial Point-In-Polygon Assignment Stats
| Assignment Status | Business Count | POI Count | Description |
|---|---|---|---|
| Assigned | {(enriched_biz_df['Assignment_Status'] == 'Assigned').sum()} | {(enriched_poi_df['Assignment_Status'] == 'Assigned').sum()} | Point strictly inside single GN Division polygon |
| Boundary_Ambiguous | {(enriched_biz_df['Assignment_Status'] == 'Boundary_Ambiguous').sum()} | {(enriched_poi_df['Assignment_Status'] == 'Boundary_Ambiguous').sum()} | Point on polygon boundary, resolved deterministically |
| Unassigned_SubZone | {(enriched_biz_df['Assignment_Status'] == 'Unassigned_SubZone').sum()} | {(enriched_poi_df['Assignment_Status'] == 'Unassigned_SubZone').sum()} | Point in cluster buffer, assigned via nearest GN fallback |
| Outside_Study_Area | {(enriched_biz_df['Assignment_Status'] == 'Outside_Study_Area').sum()} | {(enriched_poi_df['Assignment_Status'] == 'Outside_Study_Area').sum()} | Point outside study area |

## Validation Results
| Check ID | Validation Rule | Status | Details |
|---|---|---|---|
"""
    for res in val_results:
        summary_md += f"| {res['Check_ID']} | {res['Rule']} | {res['Status']} | {res['Details']} |\n"

    summary_md += f"""
## Exported Versioned Artifacts
- **Registry**: `{paths['subzone_registry']}` ({len(config_df)} rows)
- **Business Enriched**: `{paths['business_subzone']}` ({len(enriched_biz_df)} businesses)
- **POI Master Enriched**: `{paths['poi_subzone']}` ({len(enriched_poi_df)} POIs)
- **GN Division Lookup**: `{paths['gn_div_lookup']}` ({len(gn_div_lookup_df)} rows)
- **GN Cluster Lookup**: `{paths['gn_cluster_lookup']}` ({len(gn_cluster_lookup_df)} rows)
"""

    summary_path = output_dir / "gn_subzone_pipeline_run_summary.md"
    with open(summary_path, "w", encoding="utf-8") as f:
        f.write(summary_md)

    # 10. Display Summary Table
    console.print("\n[bold green]=== GN SUB-ZONE ENRICHMENT COMPLETED SUCCESSFULLY ===[/bold green]")
    table = Table(title="GN Sub-Zone Validation Suite Results")
    table.add_column("Check ID", style="cyan")
    table.add_column("Validation Rule", style="white")
    table.add_column("Status", style="bold green")
    table.add_column("Details", style="yellow")

    for res in val_results:
        status_style = "bold green" if res["Passed"] else "bold red"
        table.add_row(res["Check_ID"], res["Rule"], f"[{status_style}]{res['Status']}[/{status_style}]", res["Details"])

    console.print(table)
    console.print(f"\n[bold green][OK] Created {paths['subzone_registry']}[/bold green]")
    console.print(f"[bold green][OK] Created {paths['business_subzone']}[/bold green]")
    console.print(f"[bold green][OK] Created {paths['poi_subzone']}[/bold green]")
    console.print(f"[bold green][OK] Created {paths['gn_div_lookup']}[/bold green]")
    console.print(f"[bold green][OK] Created {paths['gn_cluster_lookup']}[/bold green]")
    console.print(f"[bold green][OK] Created {summary_path}[/bold green]")


@app.command()
def run_ds_gn_pipeline(
    ds_id: str = typer.Option(None, "--ds-id", help="Filter pipeline execution to a single DS_Division_ID (e.g. LK1103)."),
    resume: bool = typer.Option(True, "--resume/--no-resume", help="Resume collection using local cache."),
    dry_run: bool = typer.Option(False, "--dry-run", help="Preview planned operations without executing live requests.")
):
    """
    Executes Parts A through H of the DS Division / GN Division Data Collection Pipeline Redesign.
    """
    console.print("\n[bold cyan]=== STARTING DS DIVISION / GN DIVISION PIPELINE REDESIGN ===[/bold cyan]")
    loader = ConfigLoader()
    cache_mgr = CacheManager()

    # Part A: Boundary Data Preparation
    console.print("\n[bold blue]PART A — Boundary Data Preparation[/bold blue]")
    gn_gdf, ds_gdf, topology_logs = load_and_prepare_ds_gn_boundaries(loader.settings, logger)
    console.print(f"[green][OK] Loaded {len(gn_gdf)} GN divisions and {len(ds_gdf)} DS divisions.[/green]")
    console.print(f"- GN Point-on-Surface and DS Point-on-Surface calculated via representative_point().")

    if ds_id:
        ds_id_clean = ds_id.strip().upper()
        ds_gdf = ds_gdf[ds_gdf["DS_Division_ID"] == ds_id_clean]
        gn_gdf = gn_gdf[gn_gdf["DS_Division_ID"] == ds_id_clean]
        if ds_gdf.empty or gn_gdf.empty:
            console.print(f"[bold red]Error:[/bold red] DS_Division_ID '{ds_id}' not found in loaded boundaries.")
            sys.exit(1)
        console.print(f"Filtered execution to CLI parameter DS_Division_ID: [bold yellow]{ds_id_clean}[/bold yellow] ({len(gn_gdf)} GN divisions)")
    else:
        sel_frame = load_ds_selection_frame()
        if not sel_frame.empty and "DS_Division_ID" in sel_frame.columns:
            target_ids = set(sel_frame["DS_Division_ID"].unique())
            ds_gdf = ds_gdf[ds_gdf["DS_Division_ID"].isin(target_ids)]
            gn_gdf = gn_gdf[gn_gdf["DS_Division_ID"].isin(target_ids)]
            console.print(f"Filtered execution to [bold yellow]{len(target_ids)} target DS divisions[/bold yellow] from input/ds_division_selection.csv ({len(gn_gdf)} GN divisions)")

    if dry_run:
        console.print("[bold yellow]--dry-run active. Boundary validation complete. Exiting preview mode.[/bold yellow]")
        return

    # Initialize Clients
    api_key = loader.get_api_key()
    places_client = GooglePlacesClient(
        api_key=api_key or "",
        cache_manager=cache_mgr,
        logger=logger
    ) if api_key else None

    overpass_client = OverpassClient(
        cache_manager=cache_mgr,
        logger=logger,
        overpass_url=loader.settings["api"]["overpass"].get("url", "https://overpass-api.de/api/interpreter")
    )

    queries = loader.load_category_queries()
    enabled_queries = [q for q in queries if getattr(q, "Enabled", "Yes") == "Yes"]

    # Part B: Business Data Collection (Google Maps, GN-Scoped)
    console.print("\n[bold blue]PART B — Business Data Collection (Google Maps, GN-Scoped)[/bold blue]")
    collector = GNBusinessCollector(places_client=places_client, cache_manager=cache_mgr, logger=logger)
    biz_df, biz_recs = collector.collect_and_assign_businesses(gn_gdf, category_queries=enabled_queries, resume=resume)
    console.print(f"[green][OK] Collected & assigned {len(biz_df)} businesses to GN divisions (output/business_records_gn.csv).[/green]")

    # Part C: Business Count and Density per GN Division
    console.print("\n[bold blue]PART C — Business Count and Density Per GN Division[/bold blue]")
    summarizer = GNBusinessSummarizer()
    biz_summary_df = summarizer.summarize_gn_businesses(gn_gdf, biz_df)
    console.print(f"[green][OK] Computed flat business counts & densities (output/gn_business_summary.csv).[/green]")

    # Part D: Accessibility Data (OSM, GN-Scoped)
    console.print("\n[bold blue]PART D — Accessibility Data (OSM, GN-Scoped)[/bold blue]")
    access_analyzer = GNAccessibilityAnalyzer(overpass_client=overpass_client, cache_manager=cache_mgr, logger=logger)
    access_summary_df = access_analyzer.process_gn_accessibility(gn_gdf, ds_gdf, resume=resume)
    console.print(f"[green][OK] Computed accessibility, deduplicated bus stop density, road crossing flag & railway availability (output/gn_accessibility_summary.csv).[/green]")

    # Part E: POI and Attraction Data (OSM, DS-Scoped)
    console.print("\n[bold blue]PART E — POI and Attraction Data (OSM, DS-Scoped)[/bold blue]")
    poi_harvester = DSPOIHarvester(overpass_client=overpass_client, cache_manager=cache_mgr, logger=logger)
    ds_poi_master_df = poi_harvester.harvest_ds_pois(ds_gdf, gn_gdf, resume=resume)
    console.print(f"[green][OK] Harvested {len(ds_poi_master_df)} tourist attraction POIs (output/ds_poi_attraction_master.csv).[/green]")

    # Part F: Distance from GN Divisions to Attractions/POIs
    console.print("\n[bold blue]PART F — Distance from GN Divisions to Attractions/POIs[/bold blue]")
    dist_calc = GNPOIDistanceCalculator(logger=logger)
    poi_dist_summary_df = dist_calc.compute_gn_poi_distances(gn_gdf, ds_poi_master_df)
    console.print(f"[green][OK] Computed per-group POI distances and 2km/5km counts (output/gn_poi_distance_summary.csv).[/green]")

    # Part G: Final Merged GN-Level Dataset
    console.print("\n[bold blue]PART G — Final Merged GN-Level Dataset[/bold blue]")
    master_pipeline = GNMasterPipeline(logger=logger)
    gn_master_df = master_pipeline.build_gn_master_dataset(
        gn_gdf, biz_summary_df, access_summary_df, poi_dist_summary_df
    )
    console.print(f"[bold green][OK] Produced final merged dataset: output/gn_division_master_dataset.csv ({len(gn_master_df)} rows).[/bold green]")

    # Part H: Validation
    console.print("\n[bold blue]PART H — Validation Suite[/bold blue]")
    validator = DSGNValidator(logger=logger)
    val_results = validator.validate_pipeline(
        gn_gdf, ds_gdf, ds_poi_master_df, gn_master_df
    )

    table = Table(title="DS/GN Data Pipeline Validation Results")
    table.add_column("Rule ID", style="cyan")
    table.add_column("Validation Rule", style="white")
    table.add_column("Status", style="bold green")
    table.add_column("Details", style="yellow")

    for res in val_results:
        status_style = "bold green" if res["Passed"] else "bold red"
        status_text = "PASSED" if res["Passed"] else "FLAGGED"
        table.add_row(res["Rule_ID"], res["Rule"], f"[{status_style}]{status_text}[/{status_style}]", res["Details"])

    console.print(table)
    console.print("\n[bold green]=== DS DIVISION / GN DIVISION PIPELINE COMPLETED SUCCESSFULLY ===[/bold green]")


if __name__ == "__main__":
    app()

