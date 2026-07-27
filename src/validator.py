from typing import List, Dict, Any, Tuple
import pandas as pd

from src.utils import haversine_distance, generate_case_id
from src.config_loader import TownRecord


class DataValidator:
    """
    Handles global deduplication, bus station association, review flagging,
    and generating clean datasets and review queues.
    """

    def __init__(self, category_mapping: Dict[str, Any], exclusion_keywords: List[str] = None):
        self.category_mapping = category_mapping
        self.exclusion_keywords = [k.lower() for k in (exclusion_keywords or [])]

    def deduplicate_global(self, records: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Removes exact duplicate records based on Google_Place_ID."""
        seen_place_ids = set()
        deduped = []

        for rec in records:
            place_id = rec.get("Google_Place_ID")
            if place_id and place_id not in seen_place_ids:
                seen_place_ids.add(place_id)
                deduped.append(rec)

        return deduped

    def assign_case_ids(self, records: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Assigns formatted Case_ID to each record."""
        district_codes = self.category_mapping.get("district_codes", {})
        categories_cfg = self.category_mapping.get("categories", {})

        # Group sequence counter by District-Town-Category
        group_counters: Dict[str, int] = {}

        for rec in records:
            district = rec.get("District", "")
            town = rec.get("Town", "")
            category = rec.get("SME_Category", "")

            d_code = district_codes.get(district, district[:3].upper())
            t_code = town[:3].upper()
            c_code = categories_cfg.get(category, {}).get("code", category[:3].upper())

            key = f"{d_code}-{t_code}-{c_code}"
            group_counters[key] = group_counters.get(key, 0) + 1
            seq = group_counters[key]

            rec["Case_ID"] = generate_case_id(d_code, t_code, c_code, seq)

        return records

    def associate_nearest_bus_station(
        self,
        sme_records: List[Dict[str, Any]],
        bus_stations: List[Dict[str, Any]],
        town_records: Dict[str, TownRecord]
    ) -> List[Dict[str, Any]]:
        """
        Calculates Haversine distance to nearest bus station collected for the business's town.
        If no bus station is found, sets fields to None and updates Notes.
        """
        # Group bus stations by Town_ID
        town_bus_map: Dict[str, List[Dict[str, Any]]] = {}
        for bs in bus_stations:
            t_id = bs.get("Town_ID")
            if t_id not in town_bus_map:
                town_bus_map[t_id] = []
            town_bus_map[t_id].append(bs)

        for rec in sme_records:
            t_id = rec.get("Town_ID")
            sme_lat = rec.get("Latitude")
            sme_lon = rec.get("Longitude")

            if sme_lat is None or sme_lon is None:
                continue

            available_stations = town_bus_map.get(t_id, [])
            if not available_stations:
                rec["Nearest_Bus_Station_Name"] = None
                rec["Nearest_Bus_Station_Place_ID"] = None
                rec["Nearest_Bus_Station_Latitude"] = None
                rec["Nearest_Bus_Station_Longitude"] = None
                rec["Distance_to_Bus_Station_m"] = None
                rec["Notes"] = "No Google-listed bus/transit station found within search radius"
                continue

            # Find nearest bus station
            min_dist = float("inf")
            best_station = None

            for bs in available_stations:
                bs_lat = bs.get("Latitude")
                bs_lon = bs.get("Longitude")
                if bs_lat is not None and bs_lon is not None:
                    dist = haversine_distance(sme_lat, sme_lon, bs_lat, bs_lon)
                    if dist < min_dist:
                        min_dist = dist
                        best_station = bs

            if best_station:
                rec["Nearest_Bus_Station_Name"] = best_station.get("Bus_Station_Name")
                rec["Nearest_Bus_Station_Place_ID"] = best_station.get("Bus_Station_Place_ID")
                rec["Nearest_Bus_Station_Latitude"] = best_station.get("Latitude")
                rec["Nearest_Bus_Station_Longitude"] = best_station.get("Longitude")
                rec["Distance_to_Bus_Station_m"] = round(min_dist, 2)

        return sme_records

    def validate_and_flag(
        self,
        records: List[Dict[str, Any]],
        towns_map: Dict[str, TownRecord] = None,
        max_dist_multiplier: float = 1.5
    ) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], List[Dict[str, Any]]]:
        """
        Flags records for manual review queue based on data quality rules.
        
        Returns:
            Tuple of (raw_records, cleaned_records, review_queue_records)
        """
        cleaned_records = []
        review_queue = []

        # Map to detect duplicate names within same town
        town_name_counts: Dict[Tuple[str, str], int] = {}
        for rec in records:
            key = (rec.get("Town_ID", ""), rec.get("Business_Name", "").strip().lower())
            town_name_counts[key] = town_name_counts.get(key, 0) + 1

        for rec in records:
            review_reasons = []

            # Check 1: Exclusion keyword match
            name = rec.get("Business_Name", "")
            name_lower = name.lower()
            matched_keywords = [kw for kw in self.exclusion_keywords if kw in name_lower]
            if matched_keywords:
                review_reasons.append(f"Contains exclusion keyword(s): {', '.join(matched_keywords)}")

            # Check 2: Duplicate name in same town
            t_id = rec.get("Town_ID", "")
            key = (t_id, name.strip().lower())
            if town_name_counts.get(key, 0) > 1:
                review_reasons.append("Duplicate business name within same town")

            # Check 3: Missing fields
            missing_fields = []
            if not name:
                missing_fields.append("Business_Name")
            if rec.get("Latitude") is None or rec.get("Longitude") is None:
                missing_fields.append("Coordinates")
            if rec.get("Google_Rating") is None:
                missing_fields.append("Google_Rating")
            if rec.get("Google_Review_Count") is None:
                missing_fields.append("Google_Review_Count")

            if missing_fields:
                review_reasons.append(f"Missing attributes: {', '.join(missing_fields)}")

            # Check 4: Distance from town center exceeds search radius threshold
            town_rec = towns_map.get(t_id) if towns_map else None
            if town_rec and rec.get("Latitude") and rec.get("Longitude"):
                dist_center = haversine_distance(
                    rec["Latitude"], rec["Longitude"], town_rec.Latitude, town_rec.Longitude
                )
                max_allowed = town_rec.Search_Radius_m * max_dist_multiplier
                if dist_center > max_allowed:
                    review_reasons.append(
                        f"Distance from town center ({dist_center:.0f}m) exceeds threshold ({max_allowed:.0f}m)"
                    )

            if review_reasons:
                rec["Category_Match_Status"] = "Needs_Manual_Review"
                rec["Validation_Status"] = "Needs_Review"
                
                review_item = {
                    "Case_ID": rec.get("Case_ID"),
                    "Google_Place_ID": rec.get("Google_Place_ID"),
                    "Business_Name": name,
                    "Town": rec.get("Town"),
                    "SME_Category": rec.get("SME_Category"),
                    "Review_Reasons": " | ".join(review_reasons),
                    "Validation_Status": "Needs_Review"
                }
                review_queue.append(review_item)

                # Flag non-tourism exclusion keywords as Excluded, others stay in raw
                if matched_keywords:
                    rec["Validation_Status"] = "Excluded"
                else:
                    cleaned_records.append(rec)
            else:
                rec["Validation_Status"] = "Not_Checked"
                cleaned_records.append(rec)

        return records, cleaned_records, review_queue
