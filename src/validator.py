from typing import List, Dict, Any, Tuple, Optional
import pandas as pd
import geopandas as gpd
import shapely.geometry as sg

from src.utils import haversine_distance, generate_case_id


class DataValidator:
    """
    Handles candidate spatial point-in-polygon classification, global deduplication,
    multi-location conflict detection, bus station association, review queue flagging,
    and generating clean output datasets.
    """

    def __init__(
        self,
        category_mapping: Dict[str, Any],
        exclusion_keywords: List[str] = None,
        category_priority: List[str] = None
    ):
        self.category_mapping = category_mapping
        self.exclusion_keywords = [k.lower() for k in (exclusion_keywords or [])]
        self.category_priority = category_priority or [
            "Accommodation", "Food_Beverage", "Wellness", "Retail_Handicrafts", "Activity_Tour"
        ]

    def classify_candidates_spatially(
        self,
        candidate_records: List[Dict[str, Any]],
        location_boundaries_gdf: gpd.GeoDataFrame,
        adm4_gdf: Optional[gpd.GeoDataFrame] = None
    ) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], List[Dict[str, Any]], List[Dict[str, Any]], List[Dict[str, Any]]]:
        """
        Spatially tests every candidate against ALL selected dissolved location polygons.
        
        Returns:
            Tuple of (all_candidates_raw, inside_records, outside_records, edge_records, invalid_records)
        """
        inside_records = []
        outside_records = []
        edge_records = []
        invalid_records = []

        # Prepare lookup of dissolved location polygons
        loc_map = {}
        for idx, row in location_boundaries_gdf.iterrows():
            loc_map[row["Town_ID"]] = {
                "geom": row["geometry"],
                "label": row["Tourism_Location_Label"],
                "pcode": row.get("GN_PCODEs", ""),
                "b_type": row.get("Boundary_Type", ""),
                "b_source": row.get("Boundary_Source", "")
            }

        # Spatial index for ADM4 individual polygons if provided
        adm4_spatial_index = adm4_gdf.sindex if adm4_gdf is not None else None

        for rec in candidate_records:
            lat = rec.get("Latitude")
            lon = rec.get("Longitude")

            if lat is None or lon is None or pd.isna(lat) or pd.isna(lon):
                rec["Spatial_Classification"] = "Invalid_Coordinate"
                rec["Within_Town_Boundary"] = False
                rec["Assigned_Town_ID"] = None
                rec["ADM4_PCODE_Contained"] = None
                invalid_records.append(rec)
                continue

            point = sg.Point(float(lon), float(lat))

            # Test point against ALL location polygons
            matching_town_ids = []
            edge_town_ids = []

            for t_id, loc_info in loc_map.items():
                poly = loc_info["geom"]
                if poly.contains(point) or poly.within(point): # strict within
                    matching_town_ids.append(t_id)
                elif poly.touches(point) or poly.intersects(point) and not poly.contains(point):
                    edge_town_ids.append(t_id)

            # Find ADM4 P-code contained
            contained_pcode = None
            if adm4_gdf is not None:
                possible_matches_index = list(adm4_spatial_index.intersection(point.bounds))
                possible_matches = adm4_gdf.iloc[possible_matches_index]
                for p_idx, p_row in possible_matches.iterrows():
                    if p_row.geometry.contains(point):
                        contained_pcode = p_row["gn_pcode"]
                        break

            rec["ADM4_PCODE_Contained"] = contained_pcode

            # Determine Spatial Classification
            if len(matching_town_ids) == 1:
                assigned_id = matching_town_ids[0]
                rec["Spatial_Classification"] = "Inside_Boundary"
                rec["Within_Town_Boundary"] = True
                rec["Assigned_Town_ID"] = assigned_id
                rec["Town_ID"] = assigned_id
                rec["Boundary_Type"] = loc_map[assigned_id]["b_type"]
                rec["Boundary_Source"] = loc_map[assigned_id]["b_source"]
                inside_records.append(rec)

            elif len(matching_town_ids) > 1:
                rec["Spatial_Classification"] = "Multiple_Selected_Locations_Error"
                rec["Within_Town_Boundary"] = False
                rec["Assigned_Town_ID"] = None
                rec["Notes"] = f"Conflict: Point falls inside multiple location polygons: {matching_town_ids}"
                edge_records.append(rec)

            elif len(edge_town_ids) > 0:
                rec["Spatial_Classification"] = "Boundary_Edge_Review"
                rec["Within_Town_Boundary"] = False
                rec["Assigned_Town_ID"] = None
                edge_records.append(rec)

            else:
                rec["Spatial_Classification"] = "Outside_Boundary"
                rec["Within_Town_Boundary"] = False
                rec["Assigned_Town_ID"] = None
                outside_records.append(rec)

        return candidate_records, inside_records, outside_records, edge_records, invalid_records

    def deduplicate_canonical_places(
        self,
        candidate_records: List[Dict[str, Any]]
    ) -> List[Dict[str, Any]]:
        """
        Deduplicates candidate records by Google_Place_ID.
        Resolves SME category conflicts using category_priority.
        """
        grouped: Dict[str, List[Dict[str, Any]]] = {}
        for rec in candidate_records:
            pid = rec.get("Google_Place_ID")
            if not pid:
                continue
            if pid not in grouped:
                grouped[pid] = []
            grouped[pid].append(rec)

        canonical_records = []

        for pid, occurrences in grouped.items():
            if len(occurrences) == 1:
                canonical_records.append(occurrences[0].copy())
            else:
                # Pick category with highest priority
                cats = [str(occ.get("SME_Category")) for occ in occurrences if occ.get("SME_Category")]
                best_occ = occurrences[0].copy()
                best_rank = 999

                for occ in occurrences:
                    cat = occ.get("SME_Category")
                    rank = self.category_priority.index(cat) if cat in self.category_priority else 900
                    if rank < best_rank:
                        best_rank = rank
                        best_occ = occ.copy()

                if cats:
                    best_occ["Notes"] = (str(best_occ.get("Notes", "")) + f" | Category resolved from multiple queries ({', '.join(cats)}) using priority order.").strip(" | ")
                canonical_records.append(best_occ)

        return canonical_records

    def deduplicate_global(self, records: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Alias for backward compatibility with deduplicate_canonical_places."""
        return self.deduplicate_canonical_places(records)

    def assign_case_ids(self, records: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Assigns formatted Case_ID to each record."""
        district_codes = self.category_mapping.get("district_codes", {})
        categories_cfg = self.category_mapping.get("categories", {})

        group_counters: Dict[str, int] = {}

        for rec in records:
            district = rec.get("District", "")
            town = rec.get("Town", rec.get("Assigned_Town_ID", ""))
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
        bus_stations: List[Dict[str, Any]]
    ) -> List[Dict[str, Any]]:
        """
        Calculates Haversine distance to nearest bus station collected for the business's town.
        Retains station whether inside or outside boundary.
        """
        town_bus_map: Dict[str, List[Dict[str, Any]]] = {}
        for bs in bus_stations:
            t_id = bs.get("Town_ID")
            if t_id not in town_bus_map:
                town_bus_map[t_id] = []
            town_bus_map[t_id].append(bs)

        for rec in sme_records:
            t_id = rec.get("Town_ID", rec.get("Town_ID_Query", ""))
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
                rec["Notes"] = (str(rec.get("Notes", "")) + " | No Google-listed bus/transit station found").strip(" | ")
                continue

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
        towns_map: Dict[str, Any] = None,
        max_dist_multiplier: float = 1.5
    ) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], List[Dict[str, Any]]]:
        """Flags records for manual review queue based on research rules."""
        cleaned_records = []
        review_queue = []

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

            if review_reasons:
                rec["Validation_Status"] = "Needs_Review"
                
                review_item = {
                    "Case_ID": rec.get("Case_ID"),
                    "Google_Place_ID": rec.get("Google_Place_ID"),
                    "Business_Name": name,
                    "Town_ID": rec.get("Town_ID"),
                    "SME_Category": rec.get("SME_Category"),
                    "Review_Reasons": " | ".join(review_reasons),
                    "Validation_Status": "Needs_Review"
                }
                review_queue.append(review_item)

                if matched_keywords:
                    rec["Validation_Status"] = "Excluded"
                else:
                    cleaned_records.append(rec)
            else:
                rec["Validation_Status"] = "Not_Checked"
                cleaned_records.append(rec)

        return records, cleaned_records, review_queue
