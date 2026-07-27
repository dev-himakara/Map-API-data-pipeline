from typing import List, Dict, Any
import numpy as np
from sklearn.neighbors import BallTree

EARTH_RADIUS_METERS = 6371000.0


class CompetitorCalculator:
    """
    Computes competitor counts for each business within 2km and 5km radius
    using a BallTree with Haversine distance metric.
    Operates offline without calling external APIs.
    """

    @staticmethod
    def compute_competitor_counts(records: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """
        Calculates Same_Type_Competitor_Count_2km and Same_Type_Competitor_Count_5km
        for every business in the dataset.
        """
        if not records:
            return records

        # Group record indices by SME_Category
        category_groups: Dict[str, List[int]] = {}
        for idx, rec in enumerate(records):
            cat = rec.get("SME_Category", "")
            if cat not in category_groups:
                category_groups[cat] = []
            category_groups[cat].append(idx)

        # Process each category independently
        for cat, indices in category_groups.items():
            if not indices:
                continue

            # Extract valid lat/lon for this category
            valid_indices = []
            coords_deg = []
            for idx in indices:
                lat = records[idx].get("Latitude")
                lon = records[idx].get("Longitude")
                if lat is not None and lon is not None:
                    valid_indices.append(idx)
                    coords_deg.append([lat, lon])

            if len(coords_deg) == 0:
                continue

            # Convert to radians for BallTree (lat, lon)
            coords_rad = np.radians(np.array(coords_deg))

            # Build BallTree with Haversine metric
            tree = BallTree(coords_rad, metric="haversine")

            # 2km radius in radians
            r2_rad = 2000.0 / EARTH_RADIUS_METERS
            # 5km radius in radians
            r5_rad = 5000.0 / EARTH_RADIUS_METERS

            # Query counts within radius
            counts_2km = tree.query_radius(coords_rad, r=r2_rad, count_only=True)
            counts_5km = tree.query_radius(coords_rad, r=r5_rad, count_only=True)

            # Assign counts back to records (subtracting 1 to exclude the business itself)
            for i, rec_idx in enumerate(valid_indices):
                records[rec_idx]["Same_Type_Competitor_Count_2km"] = int(max(0, counts_2km[i] - 1))
                records[rec_idx]["Same_Type_Competitor_Count_5km"] = int(max(0, counts_5km[i] - 1))

        return records
