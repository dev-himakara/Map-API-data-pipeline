from typing import Dict, Any, List
from datetime import datetime
import pandas as pd

from src.config_loader import TownRecord, CategoryQueryRecord


class DataNormalizer:
    """Normalizes raw Google Places API (New) JSON responses into unified table schema."""

    def __init__(self, run_id: str):
        self.run_id = run_id
        self.collection_date = datetime.now().strftime("%Y-%m-%d")

    def normalize_places_response(
        self,
        raw_response: Dict[str, Any],
        town_rec: TownRecord,
        cat_rec: CategoryQueryRecord
    ) -> List[Dict[str, Any]]:
        """Parses raw Places Nearby Search JSON into a list of normalized SME records."""
        places = raw_response.get("places", [])
        normalized_records = []

        t_id = town_rec.get("Town_ID") if isinstance(town_rec, (dict, pd.Series)) else getattr(town_rec, "Town_ID", "")
        t_label = town_rec.get("Tourism_Location_Label", town_rec.get("Town", "")) if isinstance(town_rec, (dict, pd.Series)) else getattr(town_rec, "Tourism_Location_Label", getattr(town_rec, "Town", ""))
        t_dist = town_rec.get("District") if isinstance(town_rec, (dict, pd.Series)) else getattr(town_rec, "District", "")

        for place in places:
            place_id = place.get("id", "")
            if not place_id:
                continue

            display_name_obj = place.get("displayName", {})
            business_name = display_name_obj.get("text", "") if isinstance(display_name_obj, dict) else str(display_name_obj)

            location = place.get("location", {})
            lat = location.get("latitude", None)
            lon = location.get("longitude", None)

            record = {
                "Case_ID": "",  # Formatted later after deduplication and ordering
                "Collection_Run_ID": self.run_id,
                "Collection_Date": self.collection_date,
                "District": t_dist,
                "Tourism_Location_Label": t_label,
                "Town": t_label,
                "Town_ID": t_id,
                "SME_Category": cat_rec.SME_Category,
                "Google_Place_ID": place_id,
                "Business_Name": business_name,
                "Formatted_Address": place.get("formattedAddress", ""),
                "Latitude": lat,
                "Longitude": lon,
                "Google_Primary_Type": place.get("primaryType", ""),
                "Google_Rating": place.get("rating", None),
                "Google_Review_Count": place.get("userRatingCount", None),
                "Nearest_Bus_Station_Name": None,
                "Nearest_Bus_Station_Place_ID": None,
                "Nearest_Bus_Station_Latitude": None,
                "Nearest_Bus_Station_Longitude": None,
                "Distance_to_Bus_Station_m": None,
                "Distance_to_Main_Road_m": None,
                "Same_Type_Competitor_Count_2km": 0,
                "Same_Type_Competitor_Count_5km": 0,
                "Data_Source": "Google Places API (New) + OpenStreetMap Overpass API",
                "Data_Reliability_Rating": "Medium",
                "Validation_Status": "Not_Checked",
                "Collection_Status": "Collected",
                "Notes": "",
                "Category_Match_Status": "Auto_Matched"
            }
            normalized_records.append(record)

        return normalized_records

    def normalize_bus_stations(self, raw_response: Dict[str, Any], town_rec: TownRecord) -> List[Dict[str, Any]]:
        """Parses bus station Nearby Search JSON into normalized bus station table."""
        places = raw_response.get("places", [])
        bus_stations = []

        t_id = town_rec.get("Town_ID") if isinstance(town_rec, (dict, pd.Series)) else getattr(town_rec, "Town_ID", "")
        t_label = town_rec.get("Tourism_Location_Label", town_rec.get("Town", "")) if isinstance(town_rec, (dict, pd.Series)) else getattr(town_rec, "Tourism_Location_Label", getattr(town_rec, "Town", ""))
        t_dist = town_rec.get("District") if isinstance(town_rec, (dict, pd.Series)) else getattr(town_rec, "District", "")

        for place in places:
            place_id = place.get("id", "")
            if not place_id:
                continue

            display_name_obj = place.get("displayName", {})
            station_name = display_name_obj.get("text", "") if isinstance(display_name_obj, dict) else str(display_name_obj)

            location = place.get("location", {})
            lat = location.get("latitude", None)
            lon = location.get("longitude", None)

            station = {
                "Town_ID": t_id,
                "Tourism_Location_Label": t_label,
                "District": t_dist,
                "Bus_Station_Place_ID": place_id,
                "Bus_Station_Name": station_name,
                "Formatted_Address": place.get("formattedAddress", ""),
                "Latitude": lat,
                "Longitude": lon
            }
            bus_stations.append(station)

        return bus_stations
