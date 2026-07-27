import json
from pathlib import Path
from typing import List, Dict, Any
import pandas as pd


class ReportGenerator:
    """Generates collection logs and comprehensive JSON data quality reports."""

    def __init__(self, output_dir: Path = Path("output")):
        self.output_dir = output_dir
        self.output_dir.mkdir(parents=True, exist_ok=True)

    def generate_quality_report(
        self,
        raw_records: List[Dict[str, Any]],
        cleaned_records: List[Dict[str, Any]],
        review_queue: List[Dict[str, Any]],
        total_discovered_raw_count: int,
        live_request_count: int,
        cache_hit_count: int,
        failed_request_count: int,
        start_time_iso: str,
        end_time_iso: str
    ) -> Path:
        """Creates output/data_quality_report.json."""
        
        df_raw = pd.DataFrame(raw_records) if raw_records else pd.DataFrame()

        counts_by_district = df_raw["District"].value_counts().to_dict() if not df_raw.empty else {}
        counts_by_town = df_raw["Town"].value_counts().to_dict() if not df_raw.empty else {}
        counts_by_category = df_raw["SME_Category"].value_counts().to_dict() if not df_raw.empty else {}

        missing_ratings_count = int(df_raw["Google_Rating"].isna().sum()) if not df_raw.empty and "Google_Rating" in df_raw.columns else 0
        missing_reviews_count = int(df_raw["Google_Review_Count"].isna().sum()) if not df_raw.empty and "Google_Review_Count" in df_raw.columns else 0

        report = {
            "collection_summary": {
                "collection_start_time": start_time_iso,
                "collection_end_time": end_time_iso,
                "total_businesses_discovered_raw": total_discovered_raw_count,
                "unique_businesses_deduplicated": len(raw_records),
                "duplicates_removed_globally": max(0, total_discovered_raw_count - len(raw_records)),
                "cleaned_records_count": len(cleaned_records),
                "review_queue_flagged_count": len(review_queue)
            },
            "breakdowns": {
                "by_district": counts_by_district,
                "by_town": counts_by_town,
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
