import os
from pathlib import Path
from typing import Dict, List, Any
import yaml
import pandas as pd
from dotenv import load_dotenv
from pydantic import BaseModel, Field, field_validator

# Load environment variables from .env file if present
load_dotenv()


class TownRecord(BaseModel):
    Town_ID: str
    District: str
    Town: str
    Latitude: float
    Longitude: float
    Search_Radius_m: float
    Selected: str

    @field_validator("Selected")
    def validate_selected(cls, v: str) -> str:
        if v.strip().lower() not in ("yes", "no", "true", "false"):
            raise ValueError("Selected column must be 'Yes' or 'No'")
        return v.strip().capitalize()


class CategoryQueryRecord(BaseModel):
    SME_Category: str
    Google_Included_Type: str
    Text_Query_Template: str
    Enabled: str

    @field_validator("Enabled")
    def validate_enabled(cls, v: str) -> str:
        if v.strip().lower() not in ("yes", "no", "true", "false"):
            raise ValueError("Enabled column must be 'Yes' or 'No'")
        return v.strip().capitalize()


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
        api_key = os.getenv("GOOGLE_MAPS_API_KEY", "").strip()
        return api_key

    def load_town_sampling_frame(self, path: Path = None) -> List[TownRecord]:
        path = path or (self.input_dir / "town_sampling_frame.csv")
        if not path.exists():
            raise FileNotFoundError(f"Town sampling frame file not found: {path}")

        df = pd.read_csv(path)
        required_cols = {"Town_ID", "District", "Town", "Latitude", "Longitude", "Search_Radius_m", "Selected"}
        missing = required_cols - set(df.columns)
        if missing:
            raise ValueError(f"town_sampling_frame.csv missing required columns: {missing}")

        records = []
        for idx, row in df.iterrows():
            try:
                rec = TownRecord(
                    Town_ID=str(row["Town_ID"]).strip(),
                    District=str(row["District"]).strip(),
                    Town=str(row["Town"]).strip(),
                    Latitude=float(row["Latitude"]),
                    Longitude=float(row["Longitude"]),
                    Search_Radius_m=float(row["Search_Radius_m"]),
                    Selected=str(row["Selected"]).strip()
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

        records = []
        for idx, row in df.iterrows():
            try:
                rec = CategoryQueryRecord(
                    SME_Category=str(row["SME_Category"]).strip(),
                    Google_Included_Type=str(row["Google_Included_Type"]).strip(),
                    Text_Query_Template=str(row["Text_Query_Template"]).strip(),
                    Enabled=str(row["Enabled"]).strip()
                )
                records.append(rec)
            except Exception as e:
                raise ValueError(f"Invalid row {idx+1} in category_queries.csv: {e}")
        return records
