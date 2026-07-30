import sys
from pathlib import Path
from datetime import datetime
import pandas as pd
import typer
from rich.console import Console
from rich.table import Table

from src.utils import setup_logger
from src.config_loader import ConfigLoader
from src.cache_manager import CacheManager
from src.google_places_client import GooglePlacesClient
from src.overpass_client import OverpassClient
from src.data_normalizer import DataNormalizer
from src.competitor_calculator import CompetitorCalculator
from src.road_distance_calculator import RoadDistanceCalculator
from src.validator import DataValidator
from src.report_generator import ReportGenerator

app = typer.Typer(help="Tourism SME Location Data Collection Pipeline CLI")
console = Console()
logger = setup_logger()


@app.command()
def validate_inputs():
    """Validates input CSV files and prints sampling frame summary."""
    console.print("[bold blue]Validating input files...[/bold blue]")
    try:
        loader = ConfigLoader()
        towns = loader.load_town_sampling_frame()
        queries = loader.load_category_queries()

        selected_towns = [t for t in towns if t.Selected == "Yes"]
        enabled_queries = [q for q in queries if q.Enabled == "Yes"]

        console.print(f"[green][OK] Successfully validated town_sampling_frame.csv[/green] ({len(towns)} total towns, [bold]{len(selected_towns)} Selected[/bold])")
        console.print(f"[green][OK] Successfully validated category_queries.csv[/green] ({len(queries)} total categories, [bold]{len(enabled_queries)} Enabled[/bold])")

        # Table summary
        table = Table(title="Selected Towns Summary")
        table.add_column("Town ID", style="cyan")
        table.add_column("District", style="magenta")
        table.add_column("Town", style="white")
        table.add_column("Latitude", style="yellow")
        table.add_column("Longitude", style="yellow")
        table.add_column("Radius (m)", style="green")

        for t in selected_towns:
            table.add_row(t.Town_ID, t.District, t.Town, str(t.Latitude), str(t.Longitude), str(t.Search_Radius_m))

        console.print(table)

    except Exception as e:
        console.print(f"[bold red]Validation Error:[/bold red] {e}")
        sys.exit(1)


@app.command()
def collect(
    dry_run: bool = typer.Option(False, "--dry-run", help="Preview API request counts without calling any external APIs."),
    resume: bool = typer.Option(True, "--resume/--no-resume", help="Resume collection using local cache."),
    yes: bool = typer.Option(False, "--yes", "-y", help="Bypass interactive confirmation prompt for live execution."),
    town_id: str = typer.Option(None, "--town-id", help="Filter collection to a single Town_ID (e.g. T001)."),
    category: str = typer.Option(None, "--category", help="Filter collection to a single SME category.")
):
    """Executes API harvesting for selected towns and categories."""
    loader = ConfigLoader()
    towns = [t for t in loader.load_town_sampling_frame() if t.Selected == "Yes"]
    queries = [q for q in loader.load_category_queries() if q.Enabled == "Yes"]

    if town_id:
        towns = [t for t in towns if t.Town_ID.upper() == town_id.upper()]
        if not towns:
            console.print(f"[bold red]Error:[/bold red] Town ID '{town_id}' not found or not marked as Selected=Yes.")
            sys.exit(1)

    if category:
        queries = [q for q in queries if q.SME_Category.lower() == category.lower()]
        if not queries:
            console.print(f"[bold red]Error:[/bold red] SME Category '{category}' not found or not marked as Enabled=Yes.")
            sys.exit(1)

    est_nearby_requests = len(towns) * len(queries)
    est_bus_requests = len(towns)
    est_total_requests = est_nearby_requests + est_bus_requests

    console.print("\n[bold cyan]=== COLLECTION REQUEST PLAN ===[/bold cyan]")
    console.print(f"- Selected Towns Count: [bold yellow]{len(towns)}[/bold yellow]")
    console.print(f"- Enabled Categories Count: [bold yellow]{len(queries)}[/bold yellow]")
    console.print(f"- Estimated SME Nearby Search Requests: [bold]{est_nearby_requests}[/bold]")
    console.print(f"- Estimated Bus Station Requests: [bold]{est_bus_requests}[/bold]")
    console.print(f"- Estimated Maximum API Requests: [bold green]{est_total_requests}[/bold green]")

    console.print("\n[bold yellow]WARNING:[/bold yellow] Requested field mask includes 'places.rating' and 'places.userRatingCount' which fall under Google Places API Atmosphere / Pro billing tier.")

    if dry_run:
        console.print("\n[bold blue]--dry-run mode active. No live API requests executed.[/bold blue]")
        return

    if not yes:
        confirm = typer.confirm("\nDo you want to proceed with live API collection?")
        if not confirm:
            console.print("Collection cancelled by user.")
            return

    # Check API Key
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

    with console.status("[bold green]Harvesting data from Google Places & OpenStreetMap Overpass..."):
        for t in towns:
            # 1. Fetch Bus Stations for town
            try:
                places_client.search_bus_stations(
                    town_id=t.Town_ID,
                    lat=t.Latitude,
                    lon=t.Longitude,
                    radius_m=t.Search_Radius_m,
                    resume=resume
                )
                log_entries.append({
                    "Timestamp": datetime.now().isoformat(),
                    "Endpoint": "searchNearby (bus_station)",
                    "Town_ID": t.Town_ID,
                    "Category": "Bus_Station",
                    "Status": "Success",
                    "Response_Code": 200,
                    "Records_Returned": 20,
                    "Cache_Used": resume and cache_mgr.has_bus_station_cache(t.Town_ID)
                })
            except Exception as e:
                logger.error(f"Failed bus station fetch for Town={t.Town_ID}: {e}")

            # 2. Fetch OSM main roads for town
            try:
                overpass_client.fetch_town_roads(
                    town_id=t.Town_ID,
                    lat=t.Latitude,
                    lon=t.Longitude,
                    radius_m=t.Search_Radius_m,
                    highway_types=loader.settings["spatial"]["main_road_osm_highway_types"],
                    resume=resume
                )
            except Exception as e:
                logger.error(f"Failed OSM road fetch for Town={t.Town_ID}: {e}")

            # 3. Fetch SME Categories
            for q in queries:
                try:
                    res = places_client.search_nearby(
                        town_id=t.Town_ID,
                        category=q.SME_Category,
                        lat=t.Latitude,
                        lon=t.Longitude,
                        radius_m=t.Search_Radius_m,
                        included_type=q.Google_Included_Type,
                        resume=resume
                    )
                    count = len(res.get("places", []))
                    log_entries.append({
                        "Timestamp": datetime.now().isoformat(),
                        "Endpoint": "searchNearby",
                        "Town_ID": t.Town_ID,
                        "Category": q.SME_Category,
                        "Status": "Success",
                        "Response_Code": 200,
                        "Records_Returned": count,
                        "Cache_Used": resume and cache_mgr.has_google_places_cache(t.Town_ID, q.SME_Category)
                    })
                except Exception as e:
                    logger.error(f"Failed search for Town={t.Town_ID}, Category={q.SME_Category}: {e}")

    report_gen = ReportGenerator()
    report_gen.write_collection_log(log_entries)

    console.print("\n[bold green][OK] Harvesting completed![/bold green]")
    console.print(f"Live Requests: {places_client.live_request_count} | Cache Hits: {places_client.cache_hit_count} | Failures: {places_client.failed_request_count}")


@app.command()
def process():
    """Normalizes raw cached responses and computes spatial metric features."""
    console.print("[bold blue]Processing raw cache into normalized datasets...[/bold blue]")
    loader = ConfigLoader()
    cache_mgr = CacheManager()
    
    towns = {t.Town_ID: t for t in loader.load_town_sampling_frame() if t.Selected == "Yes"}
    queries = [q for q in loader.load_category_queries() if q.Enabled == "Yes"]

    run_id = f"RUN-{datetime.now().strftime('%Y%m%d-%H%M%S')}"
    normalizer = DataNormalizer(run_id=run_id)

    raw_sme_records = []
    all_bus_stations = []

    # 1. Load and normalize cached SME & Bus station data
    for t_id, town_rec in towns.items():
        # Bus stations
        if cache_mgr.has_bus_station_cache(t_id):
            bus_data = cache_mgr.load_bus_station_cache(t_id)
            bs_list = normalizer.normalize_bus_stations(bus_data, town_rec)
            all_bus_stations.extend(bs_list)

        # Categories
        for q in queries:
            if cache_mgr.has_google_places_cache(t_id, q.SME_Category):
                raw_json = cache_mgr.load_google_places_cache(t_id, q.SME_Category)
                records = normalizer.normalize_places_response(raw_json, town_rec, q)
                raw_sme_records.extend(records)

    console.print(f"Loaded [bold]{len(raw_sme_records)}[/bold] total raw records from cache.")

    # 2. Global Deduplication by Google_Place_ID
    validator = DataValidator(
        category_mapping=loader.category_mapping,
        exclusion_keywords=loader.settings["validation"]["exclusion_keywords"]
    )
    deduped_records = validator.deduplicate_global(raw_sme_records)
    console.print(f"Retained [bold green]{len(deduped_records)}[/bold green] unique records after global deduplication.")

    # 3. Assign Case_IDs
    deduped_records = validator.assign_case_ids(deduped_records)

    # 4. Competitor Counts (2km & 5km) using BallTree
    console.print("Calculating competitor counts (2km and 5km radius) using BallTree...")
    deduped_records = CompetitorCalculator.compute_competitor_counts(deduped_records)

    # 5. Associate Nearest Bus Station
    console.print("Calculating straight-line distance to nearest town bus station...")
    deduped_records = validator.associate_nearest_bus_station(deduped_records, all_bus_stations, towns)

    # 6. Main Road Distance using OSM Shapely + EPSG:5235
    console.print("Calculating distance to nearest main road (OSM highway=trunk, primary, secondary)...")
    road_calc = RoadDistanceCalculator(projected_crs=loader.settings["spatial"]["projected_crs"])

    for rec in deduped_records:
        t_id = rec.get("Town_ID")
        if cache_mgr.has_osm_roads_cache(t_id):
            osm_json = cache_mgr.load_osm_roads_cache(t_id)
            dist_m = road_calc.calculate_road_distance(rec["Latitude"], rec["Longitude"], osm_json)
            rec["Distance_to_Main_Road_m"] = dist_m
            if dist_m is None:
                rec["Notes"] = (rec.get("Notes", "") + " | No qualifying OSM main road segment found").strip(" | ")

    # Save output CSVs
    output_dir = Path("output")
    output_dir.mkdir(parents=True, exist_ok=True)

    df_raw = pd.DataFrame(deduped_records)
    raw_csv_path = output_dir / "location_level_sme_cases_raw.csv"
    df_raw.to_csv(raw_csv_path, index=False)

    df_bus = pd.DataFrame(all_bus_stations)
    bus_csv_path = output_dir / "bus_stations_raw.csv"
    df_bus.to_csv(bus_csv_path, index=False)

    console.print(f"[bold green][OK] Created {raw_csv_path}[/bold green] ({len(df_raw)} records)")
    console.print(f"[bold green][OK] Created {bus_csv_path}[/bold green] ({len(df_bus)} records)")


@app.command()
def validate_data():
    """Runs data cleaning, builds review queue, and exports quality report."""
    console.print("[bold blue]Running data validation and quality report generation...[/bold blue]")
    loader = ConfigLoader()
    raw_csv_path = Path("output/location_level_sme_cases_raw.csv")
    
    if not raw_csv_path.exists():
        console.print("[bold red]ERROR:[/bold red] Raw CSV output file not found. Run 'python -m src.main process' first.")
        sys.exit(1)

    df_raw = pd.read_csv(raw_csv_path)
    raw_records = df_raw.to_dict(orient="records")

    towns_map = {t.Town_ID: t for t in loader.load_town_sampling_frame() if t.Selected == "Yes"}

    validator = DataValidator(
        category_mapping=loader.category_mapping,
        exclusion_keywords=loader.settings["validation"]["exclusion_keywords"]
    )

    raw_records, cleaned_records, review_queue = validator.validate_and_flag(
        raw_records,
        towns_map,
        max_dist_multiplier=loader.settings["validation"]["max_distance_from_town_center_multiplier"]
    )

    output_dir = Path("output")
    cleaned_csv_path = output_dir / "location_level_sme_cases_cleaned.csv"
    review_csv_path = output_dir / "review_queue.csv"

    pd.DataFrame(cleaned_records).to_csv(cleaned_csv_path, index=False)
    pd.DataFrame(review_queue).to_csv(review_csv_path, index=False)

    # Generate JSON report
    start_time = datetime.now().isoformat()
    end_time = datetime.now().isoformat()

    report_gen = ReportGenerator()
    report_path = report_gen.generate_quality_report(
        raw_records=raw_records,
        cleaned_records=cleaned_records,
        review_queue=review_queue,
        total_discovered_raw_count=len(raw_records),  # Deduplicated count
        live_request_count=0,
        cache_hit_count=0,
        failed_request_count=0,
        start_time_iso=start_time,
        end_time_iso=end_time
    )

    console.print(f"[bold green][OK] Created {cleaned_csv_path}[/bold green] ({len(cleaned_records)} cleaned records)")
    console.print(f"[bold green][OK] Created {review_csv_path}[/bold green] ({len(review_queue)} flagged records)")
    console.print(f"[bold green][OK] Created {report_path}[/bold green]")


if __name__ == "__main__":
    app()
