from pathlib import Path
from typing import Dict, Any, List, Optional
import pandas as pd
import geopandas as gpd


class GNBusinessSummarizer:
    """
    Part C: Business Count and Density per GN Division.
    Calculates flat, ungrouped business category counts and densities (Count / GN_Area_km2)
    using projected equal-area CRS (EPSG:5234).
    """

    def __init__(self, categories: Optional[List[str]] = None, projected_crs: str = "EPSG:5234"):
        self.categories = categories or [
            "Accommodation",
            "Food_Beverage",
            "Wellness",
            "Retail_Handicrafts",
            "Activity_Tour"
        ]
        self.projected_crs = projected_crs

    def summarize_gn_businesses(
        self,
        gn_gdf: gpd.GeoDataFrame,
        business_records_df: pd.DataFrame
    ) -> pd.DataFrame:
        """
        Computes GN_Area_km2, category counts, category densities, and total counts/densities
        for each GN division.
        """
        # Reproject GN polygons to equal-area metric CRS to calculate area
        gn_metric = gn_gdf.to_crs(self.projected_crs)
        
        # Calculate GN_Area_km2
        gn_area_series = (gn_metric.geometry.area / 1e6).round(6)
        
        gn_summary_list: List[Dict[str, Any]] = []

        for idx, gn_row in gn_gdf.iterrows():
            gn_id = gn_row["GN_Division_ID"]
            ds_id = gn_row["DS_Division_ID"]
            area_km2 = float(gn_area_series.loc[idx])
            if area_km2 <= 0:
                area_km2 = 0.0001  # Prevent zero division

            # Filter businesses for this GN division
            if not business_records_df.empty and "GN_Division_ID" in business_records_df.columns:
                sub_biz = business_records_df[business_records_df["GN_Division_ID"] == gn_id]
                if "Business_Category" in sub_biz.columns:
                    sub_biz = sub_biz[sub_biz["Business_Category"].isin(self.categories)]
                if "Business_ID" in sub_biz.columns and "Business_Category" in sub_biz.columns:
                    sub_biz = sub_biz.drop_duplicates(subset=["Business_ID", "Business_Category"])
            else:
                sub_biz = pd.DataFrame()

            rec: Dict[str, Any] = {
                "GN_Division_ID": gn_id,
                "DS_Division_ID": ds_id,
                "GN_Area_km2": round(area_km2, 4)
            }

            category_sum = 0

            # 1. Flat Business Counts per Category (service-level supply per category)
            for cat in self.categories:
                cat_col_count = f"Business_Count_{cat}"
                if not sub_biz.empty and "Business_Category" in sub_biz.columns:
                    count = int(len(sub_biz[sub_biz["Business_Category"] == cat]))
                else:
                    count = 0
                rec[cat_col_count] = count
                category_sum += count

            # 2. Flat Business Densities per Category
            for cat in self.categories:
                cat_col_count = f"Business_Count_{cat}"
                cat_col_density = f"Business_Density_{cat}"
                count = rec[cat_col_count]
                rec[cat_col_density] = round(count / area_km2, 4)

            # 3. Totals (distinct businesses by Business_ID so multi-category SMEs are not double-counted)
            if not sub_biz.empty and "Business_ID" in sub_biz.columns:
                valid_ids = sub_biz["Business_ID"].dropna().astype(str).str.strip()
                valid_ids = valid_ids[valid_ids != ""]
                total_count = int(valid_ids.nunique())
            else:
                total_count = category_sum

            rec["Total_Business_Count"] = total_count
            rec["Total_Business_Density"] = round(total_count / area_km2, 4)

            gn_summary_list.append(rec)

        summary_df = pd.DataFrame(gn_summary_list)
        output_dir = Path("output")
        output_dir.mkdir(parents=True, exist_ok=True)
        csv_path = output_dir / "gn_business_summary.csv"
        summary_df.to_csv(csv_path, index=False)

        return summary_df
