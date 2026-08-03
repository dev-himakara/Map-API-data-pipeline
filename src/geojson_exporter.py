import json
from pathlib import Path
from typing import Dict, Any, List, Optional
import pandas as pd
import geopandas as gpd


class GeoJSONExporter:
    """
    Exports a single, unified WGS84 GeoJSON FeatureCollection combining
    focal SME businesses, OpenStreetMap POIs, empirical sub-zone centroids,
    and dissolved location boundary polygons into output/tourism_sme_poi_unified_spatial_dataset.geojson.
    """

    @staticmethod
    def _clean_properties(record: Dict[str, Any]) -> Dict[str, Any]:
        """Converts NaN/null values to None and formats types for clean GeoJSON serialization."""
        clean_props = {}
        for k, v in record.items():
            if pd.isna(v):
                clean_props[k] = None
            elif isinstance(v, (int, float, str, bool)):
                clean_props[k] = v
            else:
                clean_props[k] = str(v)
        return clean_props

    @classmethod
    def export_unified_geojson(
        cls,
        enriched_business_df: pd.DataFrame,
        poi_master_df: pd.DataFrame,
        dss_lookup_df: pd.DataFrame,
        boundaries_geojson_path: Path = Path("output/selected_tourism_location_boundaries.geojson"),
        output_path: Path = Path("output/tourism_sme_poi_unified_spatial_dataset.geojson")
    ) -> Path:
        """
        Combines businesses, POIs, sub-zone centroids, and boundaries into one single GeoJSON file.
        """
        features = []

        # 1. Focal SME Businesses (Feature_Type = "Focal_Business")
        if not enriched_business_df.empty:
            for rec in enriched_business_df.to_dict(orient="records"):
                lat = rec.get("Latitude")
                lon = rec.get("Longitude")
                if lat is not None and lon is not None and not pd.isna(lat) and not pd.isna(lon):
                    props = cls._clean_properties(rec)
                    props["Feature_Type"] = "Focal_Business"
                    feature = {
                        "type": "Feature",
                        "geometry": {
                            "type": "Point",
                            "coordinates": [float(lon), float(lat)]
                        },
                        "properties": props
                    }
                    features.append(feature)

        # 2. OSM POIs (Feature_Type = "OSM_POI")
        if not poi_master_df.empty:
            for rec in poi_master_df.to_dict(orient="records"):
                lat = rec.get("Latitude")
                lon = rec.get("Longitude")
                if lat is not None and lon is not None and not pd.isna(lat) and not pd.isna(lon):
                    props = cls._clean_properties(rec)
                    props["Feature_Type"] = "OSM_POI"
                    feature = {
                        "type": "Feature",
                        "geometry": {
                            "type": "Point",
                            "coordinates": [float(lon), float(lat)]
                        },
                        "properties": props
                    }
                    features.append(feature)

        # 3. Sub-Zone Centroids (Feature_Type = "Sub_Zone_Centroid")
        if not dss_lookup_df.empty:
            for rec in dss_lookup_df.to_dict(orient="records"):
                lat = rec.get("Sub_Zone_Centroid_Lat")
                lon = rec.get("Sub_Zone_Centroid_Lon")
                if lat is not None and lon is not None and not pd.isna(lat) and not pd.isna(lon):
                    props = cls._clean_properties(rec)
                    props["Feature_Type"] = "Sub_Zone_Centroid"
                    feature = {
                        "type": "Feature",
                        "geometry": {
                            "type": "Point",
                            "coordinates": [float(lon), float(lat)]
                        },
                        "properties": props
                    }
                    features.append(feature)

        # 4. Location Boundaries (Feature_Type = "Location_Boundary")
        if boundaries_geojson_path.exists():
            try:
                boundaries_gdf = gpd.read_file(boundaries_geojson_path)
                for idx, b_row in boundaries_gdf.iterrows():
                    geom_json = b_row.geometry.__geo_interface__ if hasattr(b_row.geometry, "__geo_interface__") else json.loads(b_row.geometry.to_json())
                    props = cls._clean_properties(b_row.drop("geometry").to_dict())
                    props["Feature_Type"] = "Location_Boundary"
                    feature = {
                        "type": "Feature",
                        "geometry": geom_json,
                        "properties": props
                    }
                    features.append(feature)
            except Exception:
                pass

        geojson_data = {
            "type": "FeatureCollection",
            "name": "Tourism_SME_POI_Unified_Spatial_Dataset",
            "crs": {
                "type": "name",
                "properties": {"name": "urn:ogc:def:crs:OGC:1.3:CRS84"}
            },
            "features": features
        }

        output_path.parent.mkdir(parents=True, exist_ok=True)
        with open(output_path, "w", encoding="utf-8") as f:
            json.dump(geojson_data, f, indent=2, ensure_ascii=False)

        return output_path
