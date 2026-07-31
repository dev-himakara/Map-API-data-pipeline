from typing import List, Dict, Any
import numpy as np
from sklearn.neighbors import BallTree

EARTH_RADIUS_METERS = 6371000.0


class CompetitorCalculator:
    """
    Computes competitor counts for focal SME cases within 2km and 5km radius
    using a BallTree with Haversine distance metric over the complete market-context dataset.
    """

    @staticmethod
    def compute_dual_dataset_competitor_counts(
        focal_records: List[Dict[str, Any]],
        market_context_records: List[Dict[str, Any]]
    ) -> List[Dict[str, Any]]:
        """
        Calculates Same_Type_Competitor_Count_2km and Same_Type_Competitor_Count_5km
        for each focal SME case using candidate establishments in the market context dataset.
        """
        if not focal_records or not market_context_records:
            for rec in focal_records:
                rec["Same_Type_Competitor_Count_2km"] = 0
                rec["Same_Type_Competitor_Count_5km"] = 0
                rec["Competitor_Context_Definition"] = (
                    "All valid deduplicated tourism SME candidates within selected-location discovery coverage; cross-boundary inclusion allowed"
                )
            return focal_records

        # Group market context candidates by SME_Category
        market_by_cat: Dict[str, Tuple[List[Dict[str, Any]], np.ndarray, BallTree]] = {}

        cat_grouped_market: Dict[str, List[Dict[str, Any]]] = {}
        for m_rec in market_context_records:
            cat = m_rec.get("SME_Category", "")
            if cat not in cat_grouped_market:
                cat_grouped_market[cat] = []
            cat_grouped_market[cat].append(m_rec)

        # Build BallTree for each category in market context
        category_trees: Dict[str, Dict[str, Any]] = {}

        for cat, m_recs in cat_grouped_market.items():
            valid_m_recs = []
            coords_deg = []
            for m_rec in m_recs:
                lat = m_rec.get("Latitude")
                lon = m_rec.get("Longitude")
                if lat is not None and lon is not None and not np.isnan(lat) and not np.isnan(lon):
                    valid_m_recs.append(m_rec)
                    coords_deg.append([lat, lon])

            if coords_deg:
                coords_rad = np.radians(np.array(coords_deg))
                tree = BallTree(coords_rad, metric="haversine")
                category_trees[cat] = {
                    "records": valid_m_recs,
                    "coords_rad": coords_rad,
                    "tree": tree,
                    "place_ids": [r.get("Google_Place_ID") for r in valid_m_recs]
                }

        # 2km and 5km radii in radians
        r2_rad = 2000.0 / EARTH_RADIUS_METERS
        r5_rad = 5000.0 / EARTH_RADIUS_METERS

        # Query counts for each focal SME case
        for f_rec in focal_records:
            f_cat = f_rec.get("SME_Category", "")
            f_lat = f_rec.get("Latitude")
            f_lon = f_rec.get("Longitude")
            f_pid = f_rec.get("Google_Place_ID")

            f_rec["Competitor_Context_Definition"] = (
                "All valid deduplicated tourism SME candidates within selected-location discovery coverage; cross-boundary inclusion allowed"
            )

            if f_lat is None or f_lon is None or np.isnan(f_lat) or np.isnan(f_lon) or f_cat not in category_trees:
                f_rec["Same_Type_Competitor_Count_2km"] = 0
                f_rec["Same_Type_Competitor_Count_5km"] = 0
                continue

            tree_info = category_trees[f_cat]
            tree = tree_info["tree"]
            place_ids = tree_info["place_ids"]

            f_coord_rad = np.radians(np.array([[f_lat, f_lon]]))

            # Query indices within radii
            ind_2km = tree.query_radius(f_coord_rad, r=r2_rad)[0]
            ind_5km = tree.query_radius(f_coord_rad, r=r5_rad)[0]

            # Exclude self
            if f_pid:
                c2 = sum(1 for idx in ind_2km if place_ids[idx] != f_pid)
                c5 = sum(1 for idx in ind_5km if place_ids[idx] != f_pid)
            else:
                m_recs = tree_info["records"]
                c2 = sum(1 for idx in ind_2km if m_recs[idx] is not f_rec)
                c5 = sum(1 for idx in ind_5km if m_recs[idx] is not f_rec)

            f_rec["Same_Type_Competitor_Count_2km"] = int(c2)
            f_rec["Same_Type_Competitor_Count_5km"] = int(c5)

        return focal_records

    @staticmethod
    def compute_competitor_counts(records: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Legacy helper for single-dataset calculations."""
        return CompetitorCalculator.compute_dual_dataset_competitor_counts(records, records)
