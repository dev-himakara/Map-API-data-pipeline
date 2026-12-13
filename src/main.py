"""
Tourism SME Location Data Collection & Baseline Aggregation Pipeline CLI

Primary entry point for executing the DS Division / GN Division Data Collection Pipeline.
"""

import sys
from collections.abc import Callable
from pathlib import Path
from datetime import datetime
from uuid import uuid4
import pandas as pd
import geopandas as gpd
import typer
from rich.console import Console
from rich.table import Table

from src.utils import setup_logger
from src.config_loader import ConfigLoader
from src.cache_manager import CacheManager
from src.google_places_client import GooglePlacesClient
from src.overpass_client import OverpassClient

from src.ds_gn_boundary_manager import load_and_prepare_ds_gn_boundaries, load_ds_selection_frame
from src.business_classifier import BusinessClassifier
from src.gn_business_collector import GNBusinessCollector
from src.gn_business_summarizer import GNBusinessSummarizer
from src.gn_accessibility_analyzer import GNAccessibilityAnalyzer
from src.ds_poi_harvester import DSPOIHarvester
from src.gn_poi_distance_calculator import GNPOIDistanceCalculator
from src.gn_master_pipeline import GNMasterPipeline
from src.ds_gn_validator import DSGNValidator
from src.db_exporter import SupabasePostGISExporter

app = typer.Typer(
    help="Tourism SME & Accessibility Data Collection Pipeline CLI (DS/GN Division Model)"
)
console = Console()
logger = setup_logger("sme_collector")


@app.command()
def run_ds_gn_pipeline(
    ds_id: str = typer.Option(
        None,
        "--ds-id",
        help="Filter pipeline execution to a single DS_Division_ID (e.g. LK3239 for Weligama)."
    ),
    destination_type: str = typer.Option(
        None,
        "--destination-type",
        help="Specify the destination type (e.g., Coastal, Cultural) for the target DS division."
    ),
    resume: bool = typer.Option(
        True,
        "--resume/--no-resume",
        help="Resume collection using local HTTP response cache."
    ),
    dry_run: bool = typer.Option(
        False,
        "--dry-run",
        help="Preview planned operations without executing live network requests."
    ),
    db_export: bool = typer.Option(
        False,
        "--db-export",
        help="Export live pipeline outputs to Supabase / PostgreSQL + PostGIS database."
    ),
    reset_schema: bool = typer.Option(
        False,
        "--reset-schema",
        help="Drop and recreate normalized database tables before exporting."
    )
):
    """
    Executes Parts A through H of the DS Division / GN Division Data Collection Pipeline.
    """
    execute_pipeline(ds_id, destination_type, resume, dry_run, db_export, reset_schema)


def execute_pipeline(
    ds_id: str | None,
    destination_type: str | None = None,
    resume: bool = True,
    dry_run: bool = False,
    db_export: bool = False,
    reset_schema: bool = False,
    *,
    strict: bool = False,
    gn_boundary: str | None = None,
    ds_boundary: str | None = None,
    places_request_limit: int | None = None,
    progress: Callable[..., None] | None = None,
) -> str | None:
    """Run the collection stages and return the run ID after successful publication."""
    if strict and not (ds_id and db_export and not dry_run and not reset_schema):
        raise ValueError("Integrated collection requires one DS and a non-destructive database export.")
    console.print("\n[bold cyan]=== STARTING DS DIVISION / GN DIVISION PIPELINE ===[/bold cyan]")
    loader = ConfigLoader()
    api_key = None if dry_run else loader.get_api_key()
    if strict and not api_key:
        raise ValueError("Google Places credentials are required for integrated collection.")
    cache_mgr = CacheManager()

    # Part A: Boundary Data Preparation
    if progress is not None:
        progress("boundaries")
    console.print("\n[bold blue]PART A — Boundary Data Preparation[/bold blue]")
    gn_gdf, ds_gdf, topology_logs = load_and_prepare_ds_gn_boundaries(
        loader.settings, logger, gn_file_path=gn_boundary, ds_file_path=ds_boundary,
    )
    console.print(f"[green][OK] Loaded {len(gn_gdf)} GN divisions and {len(ds_gdf)} DS divisions.[/green]")
    console.print("- GN Point-on-Surface and DS Point-on-Surface calculated via representative_point().")

    ds_dest_map = {}

    if ds_id:
        ds_id_clean = ds_id.strip().upper()
        ds_gdf = ds_gdf[ds_gdf["DS_Division_ID"] == ds_id_clean]
        gn_gdf = gn_gdf[gn_gdf["DS_Division_ID"] == ds_id_clean]
        if ds_gdf.empty or gn_gdf.empty:
            console.print(f"[bold red]Error:[/bold red] DS_Division_ID '{ds_id}' not found in loaded boundaries.")
            if strict:
                raise ValueError(f"No boundary coverage for DS {ds_id_clean}.")
            sys.exit(1)
        console.print(
            f"Filtered execution to CLI parameter DS_Division_ID: "
            f"[bold yellow]{ds_id_clean}[/bold yellow] ({len(gn_gdf)} GN divisions)"
        )
        if destination_type:
            ds_dest_map[ds_id_clean] = destination_type
        elif strict:
            configured = pd.read_csv("input/ds_division_selection.csv")
            matching = configured.loc[configured["DS_Division_ID"] == ds_id_clean, "Destination_Type"].dropna()
            if not matching.empty:
                ds_dest_map[ds_id_clean] = str(matching.iloc[0])
    else:
        sel_frame = load_ds_selection_frame()
        if not sel_frame.empty and "DS_Division_ID" in sel_frame.columns:
            target_ids = set(sel_frame["DS_Division_ID"].unique())
            ds_gdf = ds_gdf[ds_gdf["DS_Division_ID"].isin(target_ids)]
            gn_gdf = gn_gdf[gn_gdf["DS_Division_ID"].isin(target_ids)]
            
            if "Destination_Type" in sel_frame.columns:
                ds_dest_map = dict(zip(sel_frame["DS_Division_ID"], sel_frame["Destination_Type"]))

            console.print(
                f"Filtered execution to [bold yellow]{len(target_ids)} target DS divisions[/bold yellow] "
                f"from input/ds_division_selection.csv ({len(gn_gdf)} GN divisions)"
            )

    if dry_run:
        console.print("[bold yellow]--dry-run active. Boundary validation complete. Exiting preview mode.[/bold yellow]")
        return

    # Initialize API Clients
    api_key = loader.get_api_key()
    places_cfg = loader.settings.get("api", {}).get("google_places", {})
    places_client = GooglePlacesClient(
        api_key=api_key or "",
        cache_manager=cache_mgr,
        logger=logger,
        nearby_url=places_cfg.get("nearby_url", "https://places.googleapis.com/v1/places:searchNearby"),
        text_search_url=places_cfg.get("text_search_url", "https://places.googleapis.com/v1/places:searchText"),
        request_delay_seconds=float(places_cfg.get("request_delay_seconds", 1.0)),
        max_retries=int(places_cfg.get("max_retries", 3)),
        retry_backoff_factor=float(places_cfg.get("retry_backoff_factor", 2.0)),
        max_total_requests_per_run=(
            places_request_limit if places_request_limit is not None else places_cfg.get("max_total_requests_per_run")
        ),
        strict=strict,
    ) if api_key else None

    overpass_cfg = loader.settings.get("api", {}).get("overpass", {})
    overpass_client = OverpassClient(
        cache_manager=cache_mgr,
        logger=logger,
        overpass_url=overpass_cfg.get("url", "https://overpass-api.de/api/interpreter"),
        fallback_urls=overpass_cfg.get("fallback_urls"),
        request_delay_seconds=float(overpass_cfg.get("request_delay_seconds", 2.0)),
        timeout_seconds=int(overpass_cfg.get("timeout_seconds", 90)),
        max_retries=int(overpass_cfg.get("max_retries", 3)),
        strict=strict,
    )

    queries = loader.load_category_queries()
    enabled_queries = [q for q in queries if getattr(q, "Enabled", "Yes") == "Yes"]
    if strict and not enabled_queries:
        raise ValueError("No Google Places category queries are enabled.")
    if strict and not resume and places_client is not None:
        places_client.require_request_budget(len(gn_gdf) * len(enabled_queries))

    # Part B: Accessibility Data (OSM, GN-Scoped)
    if progress is not None:
        progress("accessibility")
    console.print("\n[bold blue]PART B — Accessibility Data (OSM, GN-Scoped)[/bold blue]")
    access_analyzer = GNAccessibilityAnalyzer(overpass_client=overpass_client, cache_manager=cache_mgr, logger=logger)
    access_summary_df = access_analyzer.process_gn_accessibility(gn_gdf, ds_gdf, resume=resume, strict=strict)
    console.print(
        "[green][OK] Computed accessibility, deduplicated bus stop density, road crossing flag & "
        "railway availability (output/gn_accessibility_summary.csv).[/green]"
    )

    # Part C: POI and Attraction Data (OSM, DS-Scoped)
    if progress is not None:
        progress("attractions")
    console.print("\n[bold blue]PART C — POI and Attraction Data (OSM, DS-Scoped)[/bold blue]")
    poi_harvester = DSPOIHarvester(overpass_client=overpass_client, cache_manager=cache_mgr, logger=logger)
    ds_poi_master_df = poi_harvester.harvest_ds_pois(ds_gdf, gn_gdf, resume=resume)
    console.print(f"[green][OK] Harvested {len(ds_poi_master_df)} tourist attraction POIs (output/ds_poi_attraction_master.csv).[/green]")

    # Part D: Business Data Collection (Google Places API, GN-Scoped)
    console.print("\n[bold blue]PART D — Business Data Collection (Google Maps, GN-Scoped)[/bold blue]")
    classifier = BusinessClassifier(category_mapping=loader.category_mapping, settings=loader.settings)
    collector = GNBusinessCollector(
        places_client=places_client,
        cache_manager=cache_mgr,
        logger=logger,
        classifier=classifier,
        subdivision_trigger_count=int(places_cfg.get("subdivision_trigger_count", 60)),
        max_subdivision_depth=int(places_cfg.get("max_subdivision_depth", 1)),
        max_results_per_request=int(places_cfg.get("max_results_per_request", 20)),
        max_pages_per_query=int(places_cfg.get("max_pages_per_query", 3)),
    )
    biz_df, _ = collector.collect_and_assign_businesses(
        gn_gdf, category_queries=enabled_queries, resume=resume, progress=progress,
    )
    console.print(f"[green][OK] Collected & assigned {len(biz_df)} businesses to GN divisions (output/business_records_gn.csv).[/green]")

    # Part E: Business Count and Density Per GN Division
    console.print("\n[bold blue]PART E — Business Count and Density Per GN Division[/bold blue]")
    summarizer = GNBusinessSummarizer()
    biz_summary_df = summarizer.summarize_gn_businesses(gn_gdf, biz_df)
    console.print("[green][OK] Computed flat business counts & densities (output/gn_business_summary.csv).[/green]")

    # Part F: Distance from GN Divisions to Attractions/POIs
    console.print("\n[bold blue]PART F — Distance from GN Divisions to Attractions/POIs[/bold blue]")
    dist_calc = GNPOIDistanceCalculator(logger=logger)
    poi_dist_summary_df = dist_calc.compute_gn_poi_distances(gn_gdf, ds_poi_master_df)
    console.print("[green][OK] Computed per-group POI distances and 2km/5km counts (output/gn_poi_distance_summary.csv).[/green]")

    # Part G: Final Merged GN-Level Dataset
    if progress is not None:
        progress("checking_evidence")
    console.print("\n[bold blue]PART G — Final Merged GN-Level Dataset[/bold blue]")
    master_pipeline = GNMasterPipeline(logger=logger, run_id=f"RUN-{uuid4().hex}" if strict else None)
    gn_master_df = master_pipeline.build_gn_master_dataset(
        gn_gdf, biz_summary_df, access_summary_df, poi_dist_summary_df, ds_dest_map=ds_dest_map
    )
    console.print(
        f"[bold green][OK] Produced final merged dataset: output/gn_division_master_dataset.csv "
        f"({len(gn_master_df)} rows).[/bold green]"
    )

    # Part H: Validation Suite
    console.print("\n[bold blue]PART H — Validation Suite[/bold blue]")
    validator = DSGNValidator(logger=logger, operational_bbox=loader.get_operational_bbox())
    val_results = validator.validate_pipeline(
        gn_gdf, ds_gdf, ds_poi_master_df, gn_master_df,
        projected_crs=loader.settings.get("spatial", {}).get("projected_crs", "EPSG:5234"),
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
    failed_rules = [res["Rule_ID"] for res in val_results if not res["Passed"]]
    if strict and failed_rules:
        raise ValueError(f"Collection failed validation: {', '.join(failed_rules)}.")

    # Optional PostGIS Database Export
    if db_export:
        if progress is not None:
            progress("saving_evidence")
        console.print("\n[bold blue]PART I — Cloud PostGIS Database Export (Supabase)[/bold blue]")
        try:
            db_exporter = SupabasePostGISExporter(logger=logger)
            results = db_exporter.sync_from_output_dir(
                gn_gdf=gn_gdf, ds_gdf=ds_gdf, reset_schema=reset_schema, prepare_schema=not strict,
            )
            if strict and not results.get("dss_published_batches"):
                raise RuntimeError("The collected batch was not published successfully.")
            for tbl, ok in results.items():
                status_str = "[bold green]SYNCED[/bold green]" if ok else "[bold red]FAILED[/bold red]"
                console.print(f" - Table [yellow]{tbl}[/yellow]: {status_str}")
        except Exception as e:
            if strict:
                raise
            console.print(f"[bold red]Database Sync Failed:[/bold red] {e}")

    console.print("\n[bold green]=== DS DIVISION / GN DIVISION PIPELINE COMPLETED SUCCESSFULLY ===[/bold green]")
    return master_pipeline.run_id if strict else None


def _detect_output_ds_ids(output_dir: Path = Path("output")) -> set:
    """Collects unique DS division IDs present in generated output CSVs."""
    ds_ids = set()
    for fname, col in (
        ("gn_division_master_dataset.csv", "ds_id"),
        ("business_records_gn.csv", "DS_Division_ID"),
        ("ds_poi_attraction_master.csv", "DS_Division_ID"),
    ):
        fpath = output_dir / fname
        if not fpath.exists() or fpath.stat().st_size == 0:
            continue
        try:
            df = pd.read_csv(fpath, usecols=[col])
            ds_ids.update(df[col].dropna().astype(str).str.strip().str.upper().unique())
        except Exception:
            continue
    return {d for d in ds_ids if d}


@app.command()
def sync_db(
    ds_id: str = typer.Option(
        None,
        "--ds-id",
        help="Optional DS_Division_ID to filter boundary sync (auto-detected from output/ CSVs by default)."
    ),
    all_boundaries: bool = typer.Option(
        False,
        "--all-boundaries",
        help="Sync all 14,043 GN and 339 DS boundaries instead of only DS divisions present in output/."
    ),
    reset_schema: bool = typer.Option(
        False,
        "--reset-schema",
        help="Drop and recreate normalized database tables (useful when migrating from legacy flat tables)."
    )
):
    """
    Manually syncs generated pipeline output datasets and boundaries to Supabase PostgreSQL + PostGIS.
    """
    console.print("\n[bold cyan]=== SYNCING OUTPUTS TO SUPABASE POSTGIS DATABASE ===[/bold cyan]")
    loader = ConfigLoader()
    gn_gdf, ds_gdf, _ = load_and_prepare_ds_gn_boundaries(loader.settings, logger)

    if not all_boundaries:
        target_ds_ids = {ds_id.strip().upper()} if ds_id else _detect_output_ds_ids()
        if target_ds_ids:
            gn_gdf = gn_gdf[gn_gdf["DS_Division_ID"].isin(target_ds_ids)]
            ds_gdf = ds_gdf[ds_gdf["DS_Division_ID"].isin(target_ds_ids)]
            console.print(
                f"Filtered boundary sync to [bold yellow]{len(target_ds_ids)} DS division(s)[/bold yellow] "
                f"({len(gn_gdf)} GN boundaries). Use --all-boundaries to sync all country boundaries."
            )

    try:
        db_exporter = SupabasePostGISExporter(logger=logger)
        results = db_exporter.sync_from_output_dir(
            gn_gdf=gn_gdf, ds_gdf=ds_gdf, reset_schema=reset_schema
        )
        for tbl, ok in results.items():
            status_str = "[bold green]SYNCED[/bold green]" if ok else "[bold red]FAILED[/bold red]"
            console.print(f" - Table [yellow]{tbl}[/yellow]: {status_str}")
        console.print("\n[bold green]Database sync completed successfully![/bold green]")
    except Exception as e:
        console.print(f"\n[bold red]Database sync failed:[/bold red] {e}")


@app.command()
def validate_boundaries():
    """
    Loads and validates official DS and GN boundary GeoJSON files.
    """
    console.print("\n[bold cyan]=== VALIDATING DS / GN BOUNDARIES ===[/bold cyan]")
    loader = ConfigLoader()
    gn_gdf, ds_gdf, logs = load_and_prepare_ds_gn_boundaries(loader.settings, logger)
    console.print(f"[green][OK] Loaded {len(gn_gdf)} GN divisions and {len(ds_gdf)} DS divisions successfully.[/green]")
    for log in logs:
        console.print(f" - {log.get('Rule_ID')}: {log.get('Details')}")


@app.command()
def show_selection():
    """
    Displays the active target DS Division selection from input/ds_division_selection.csv.
    """
    sel_df = load_ds_selection_frame()
    if sel_df.empty:
        console.print("[bold red]No target DS divisions selected in input/ds_division_selection.csv[/bold red]")
        return

    table = Table(title="Active Target DS Divisions Selection")
    table.add_column("District", style="cyan")
    table.add_column("DS Division ID", style="bold yellow")
    table.add_column("DS Division Name", style="white")
    table.add_column("Selected", style="bold green")
    table.add_column("Destination Type", style="bold magenta")
    table.add_column("Notes", style="dim")

    for _, row in sel_df.iterrows():
        table.add_row(
            str(row.get("District_Name", "")),
            str(row.get("DS_Division_ID", "")),
            str(row.get("DS_Division_Name", "")),
            str(row.get("Selected", "")),
            str(row.get("Destination_Type", "")),
            str(row.get("Notes", ""))
        )
    console.print(table)


if __name__ == "__main__":
    app()
