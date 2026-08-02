import json
from pathlib import Path
from typing import List, Dict, Any, Optional
import pandas as pd


class ReportGenerator:
    """Generates collection logs and comprehensive JSON data quality reports with GN boundary metrics."""

    def __init__(self, output_dir: Path = Path("output/logs")):
        self.output_dir = output_dir
        self.output_dir.mkdir(parents=True, exist_ok=True)


    def generate_quality_report(
        self,
        config: Dict[str, Any],
        raw_candidates: List[Dict[str, Any]],
        inside_records: List[Dict[str, Any]],
        outside_records: List[Dict[str, Any]],
        edge_records: List[Dict[str, Any]],
        invalid_records: List[Dict[str, Any]],
        cleaned_records: List[Dict[str, Any]],
        review_queue: List[Dict[str, Any]],
        search_params_df: Optional[pd.DataFrame] = None,
        boundary_meta_df: Optional[pd.DataFrame] = None,
        live_request_count: int = 0,
        cache_hit_count: int = 0,
        failed_request_count: int = 0,
        start_time_iso: str = "",
        end_time_iso: str = ""
    ) -> Path:
        """Creates output/data_quality_report.json."""

        boundary_cfg = config.get("boundary", {})
        
        df_inside = pd.DataFrame(inside_records) if inside_records else pd.DataFrame()
        df_cleaned = pd.DataFrame(cleaned_records) if cleaned_records else pd.DataFrame()
        df_cand = pd.DataFrame(raw_candidates) if raw_candidates else pd.DataFrame()

        counts_by_district = df_cleaned["District"].value_counts().to_dict() if not df_cleaned.empty and "District" in df_cleaned.columns else {}
        counts_by_ds = df_cleaned["DS_Division"].value_counts().to_dict() if not df_cleaned.empty and "DS_Division" in df_cleaned.columns else {}
        counts_by_town = df_cleaned["Town_ID"].value_counts().to_dict() if not df_cleaned.empty and "Town_ID" in df_cleaned.columns else {}
        counts_by_category = df_cleaned["SME_Category"].value_counts().to_dict() if not df_cleaned.empty and "SME_Category" in df_cleaned.columns else {}

        missing_ratings_count = int(df_cleaned["Google_Rating"].isna().sum()) if not df_cleaned.empty and "Google_Rating" in df_cleaned.columns else 0
        missing_reviews_count = int(df_cleaned["Google_Review_Count"].isna().sum()) if not df_cleaned.empty and "Google_Review_Count" in df_cleaned.columns else 0

        # Unique Google_Place_IDs
        unique_pids = len(set(df_cand["Google_Place_ID"])) if not df_cand.empty and "Google_Place_ID" in df_cand.columns else 0

        # Location search parameters lookup
        radii_summary = search_params_df.to_dict(orient="records") if search_params_df is not None else []
        boundary_summary = boundary_meta_df.to_dict(orient="records") if boundary_meta_df is not None else []

        report = {
            "boundary_provenance": {
                "source_file": boundary_cfg.get("source_file"),
                "source_name": boundary_cfg.get("source_name"),
                "dataset_version": boundary_cfg.get("dataset_version"),
                "source_crs": boundary_cfg.get("source_crs_expected"),
                "working_crs": boundary_cfg.get("working_crs"),
                "strict_within_predicate": boundary_cfg.get("strict_within_predicate", True),
                "allow_noncontiguous_cluster": boundary_cfg.get("allow_noncontiguous_cluster", False)
            },
            "collection_summary": {
                "collection_start_time": start_time_iso,
                "collection_end_time": end_time_iso,
                "total_api_candidates_harvested": len(raw_candidates),
                "unique_google_place_ids": unique_pids,
                "inside_boundary_focal_cases": len(inside_records),
                "outside_boundary_candidates": len(outside_records),
                "boundary_edge_review_candidates": len(edge_records),
                "invalid_coordinate_candidates": len(invalid_records),
                "final_cleaned_focal_sme_cases": len(cleaned_records),
                "review_queue_flagged_count": len(review_queue)
            },
            "location_boundaries_meta": boundary_summary,
            "location_search_parameters": radii_summary,
            "focal_sme_breakdowns": {
                "by_district": counts_by_district,
                "by_ds_division": counts_by_ds,
                "by_town_id": counts_by_town,
                "by_category": counts_by_category
            },
            "data_quality_issues": {
                "missing_ratings_count": missing_ratings_count,
                "missing_reviews_count": missing_reviews_count
            },
            "api_performance_metrics": {
                "live_api_requests": live_request_count,
                "cached_responses_reused": cache_hit_count,
                "failed_api_requests": failed_request_count
            }
        }

        report_path = self.output_dir / "data_quality_report.json"
        with open(report_path, "w", encoding="utf-8") as f:
            json.dump(report, f, indent=2, ensure_ascii=False)

        return report_path

    def write_collection_log(self, log_entries: List[Dict[str, Any]]) -> Path:
        """Writes output/collection_log.csv."""
        log_path = self.output_dir / "collection_log.csv"
        df = pd.DataFrame(log_entries) if log_entries else pd.DataFrame(columns=[
            "Timestamp", "Endpoint", "Town_ID", "Category", "Status", "Response_Code", "Records_Returned", "Cache_Used"
        ])
        df.to_csv(log_path, index=False)
        return log_path
