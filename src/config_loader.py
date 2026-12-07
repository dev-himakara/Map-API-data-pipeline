import os
from pathlib import Path
from typing import Dict, List, Any, Optional
import yaml
import pandas as pd
from dotenv import load_dotenv
from pydantic import BaseModel, Field, field_validator

load_dotenv()


class TownSamplingRecord(BaseModel):
    Town_ID: str
    Tourism_Location_Label: str
    District: str
    DS_Division: str
    GN_Names: Optional[str] = ""
    GN_PCODEs: Optional[str] = ""
    Boundary_Type: str
    Boundary_Source: str
    Search_Buffer_m: float
    Selected: str
    Notes: Optional[str] = ""

    @field_validator("Selected")
    def validate_selected(cls, v: str) -> str:
        if str(v).strip().lower() not in ("yes", "no", "true", "false"):
            raise ValueError("Selected column must be 'Yes' or 'No'")
        return str(v).strip().capitalize()


TownRecord = TownSamplingRecord


class CategoryQueryRecord(BaseModel):
    SME_Category: str
    Google_Included_Type: str
    Text_Query_Template: str
    Enabled: str
    Google_Included_Types: Optional[List[str]] = None
    Google_Excluded_Types: Optional[List[str]] = None

    @field_validator("Enabled")
    def validate_enabled(cls, v: str) -> str:
        if str(v).strip().lower() not in ("yes", "no", "true", "false"):
            raise ValueError("Enabled column must be 'Yes' or 'No'")
        return str(v).strip().capitalize()

    def resolved_included_types(self) -> List[str]:
        """Returns configured included types list, falling back to Google_Included_Type."""
        if self.Google_Included_Types:
            return self.Google_Included_Types
        return [self.Google_Included_Type] if self.Google_Included_Type else []

    def resolved_excluded_types(self) -> List[str]:
        """Returns configured excluded types list (empty list if none)."""
        return self.Google_Excluded_Types or []


class ConfigLoader:
    """Handles loading settings, category mappings, and validating input files."""

    def __init__(self, base_dir: Path = Path(".")):
        self.base_dir = base_dir
        self.config_dir = base_dir / "config"
        self.input_dir = base_dir / "input"
        
        self.settings: Dict[str, Any] = self._load_yaml(self.config_dir / "settings.yaml")
        self.category_mapping: Dict[str, Any] = self._load_yaml(self.config_dir / "category_mapping.yaml")

    def _load_yaml(self, file_path: Path) -> Dict[str, Any]:
        if not file_path.exists():
            raise FileNotFoundError(f"Configuration file not found: {file_path}")
        with open(file_path, "r", encoding="utf-8") as f:
            return yaml.safe_load(f) or {}

    def get_api_key(self) -> str:
        return os.getenv("GOOGLE_MAPS_API_KEY", "").strip() or os.getenv("GOOGLE_PLACES_API_KEY", "").strip()

    def get_operational_bbox(self) -> "OperationalBBox":
        """Loads and validates the central operational bounding box definition."""
        from src.spatial_bounds import load_operational_bbox
        return load_operational_bbox(self.settings, config_path=self.config_dir / "settings.yaml")

    def load_town_sampling_frame(self, path: Path = None) -> List[TownSamplingRecord]:
        path = path or (self.input_dir / "town_sampling_frame.csv")
        if not path.exists():
            raise FileNotFoundError(f"Town sampling frame file not found: {path}")

        df = pd.read_csv(path)
        
        # Check required schema columns (GN_Names or GN_PCODEs required)
        required_cols = {
            "Town_ID", "Tourism_Location_Label", "District", "DS_Division",
            "Boundary_Type", "Boundary_Source", "Search_Buffer_m", "Selected"
        }
        missing = required_cols - set(df.columns)
        if missing:
            raise ValueError(f"town_sampling_frame.csv missing required schema columns: {missing}")

        if "GN_Names" not in df.columns and "GN_PCODEs" not in df.columns:
            raise ValueError("town_sampling_frame.csv must contain at least 'GN_Names' or 'GN_PCODEs' column.")

        records = []
        for idx, row in df.iterrows():
            try:
                rec = TownSamplingRecord(
                    Town_ID=str(row["Town_ID"]).strip(),
                    Tourism_Location_Label=str(row["Tourism_Location_Label"]).strip(),
                    District=str(row["District"]).strip(),
                    DS_Division=str(row["DS_Division"]).strip(),
                    GN_Names=str(row.get("GN_Names", "")).strip() if pd.notna(row.get("GN_Names")) else "",
                    GN_PCODEs=str(row.get("GN_PCODEs", "")).strip() if pd.notna(row.get("GN_PCODEs")) else "",
                    Boundary_Type=str(row["Boundary_Type"]).strip(),
                    Boundary_Source=str(row["Boundary_Source"]).strip(),
                    Search_Buffer_m=float(row["Search_Buffer_m"]),
                    Selected=str(row["Selected"]).strip(),
                    Notes=str(row.get("Notes", "")).strip() if pd.notna(row.get("Notes")) else ""
                )
                records.append(rec)
            except Exception as e:
                raise ValueError(f"Invalid row {idx+1} in town_sampling_frame.csv: {e}")
        return records

    def load_category_queries(self, path: Path = None) -> List[CategoryQueryRecord]:
        path = path or (self.input_dir / "category_queries.csv")
        if not path.exists():
            raise FileNotFoundError(f"Category queries file not found: {path}")

        df = pd.read_csv(path)
        required_cols = {"SME_Category", "Google_Included_Type", "Text_Query_Template", "Enabled"}
        missing = required_cols - set(df.columns)
        if missing:
            raise ValueError(f"category_queries.csv missing required columns: {missing}")

        def _parse_pipe_list(val: Any) -> Optional[List[str]]:
            if pd.isna(val):
                return None
            items = [x.strip() for x in str(val).split("|") if x.strip()]
            return items or None

        cat_cfg = self.category_mapping.get("categories", {})

        records = []
        for idx, row in df.iterrows():
            try:
                sme_cat = str(row["SME_Category"]).strip()
                cat_defaults = cat_cfg.get(sme_cat, {})
                inc_types = _parse_pipe_list(row.get("Google_Included_Types")) or cat_defaults.get("google_included_types")
                exc_types = _parse_pipe_list(row.get("Google_Excluded_Types")) or cat_defaults.get("google_excluded_types")

                rec = CategoryQueryRecord(
                    SME_Category=sme_cat,
                    Google_Included_Type=str(row["Google_Included_Type"]).strip(),
                    Text_Query_Template=str(row["Text_Query_Template"]).strip(),
                    Enabled=str(row["Enabled"]).strip(),
                    Google_Included_Types=list(inc_types) if inc_types else None,
                    Google_Excluded_Types=list(exc_types) if exc_types else None,
                )
                records.append(rec)
            except Exception as e:
                raise ValueError(f"Invalid row {idx+1} in category_queries.csv: {e}")
        return records
