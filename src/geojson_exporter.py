import json
from pathlib import Path
from typing import Dict, Any, List, Optional
import pandas as pd
import geopandas as gpd


class GeoJSONExporter:
    """
    Exports a single, unified WGS84 GeoJSON FeatureCollection combining
    focal SME businesses, OpenStreetMap POIs (Points, Lines, Polygons),
    empirical sub-zone boundaries and centroids, and location boundary polygons
    into output/tourism_sme_poi_unified_spatial_dataset.geojson.
    """

    @staticmethod
    def _clean_properties(record: Dict[str, Any]) -> Dict[str, Any]:
        """Converts NaN/null values to None and formats types for clean GeoJSON serialization."""
        clean_props = {}
        for k, v in record.items():
            if k in ("Raw_Geometry_JSON", "Geometry_JSON", "subzone_polygon_geometry", "c_df"):
                continue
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
        subzone_records: Optional[List[Dict[str, Any]]] = None,
        boundaries_geojson_path: Path = Path("output/selected_tourism_location_boundaries.geojson"),
        output_path: Path = Path("output/tourism_sme_poi_unified_spatial_dataset.geojson")
    ) -> Path:
        """
        Combines businesses, POIs (points, lines, polygons), sub-zone polygons/centroids,
        and location boundaries into one single GeoJSON file.
        """
        features = []

        # 1. Location Boundaries (Feature_Type = "Location_Boundary")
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

        # 2. Sub-Zone Boundary Polygons (Feature_Type = "Sub_Zone_Boundary")
        if subzone_records:
            for sz_info in subzone_records:
                sz_geom = sz_info.get("subzone_polygon_geometry")
                if sz_geom:
                    props = cls._clean_properties(sz_info)
                    props["Feature_Type"] = "Sub_Zone_Boundary"
                    feature = {
                        "type": "Feature",
                        "geometry": sz_geom,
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

        # 4. OSM POIs (Points, Lines, Polygons)
        if not poi_master_df.empty:
            for rec in poi_master_df.to_dict(orient="records"):
                # Filter out POIs marked outside location boundary and buffer
                is_in = rec.get("Is_Inside_Location_Boundary")
                is_buf = rec.get("Is_Buffer_Only")
                if is_in is False and is_buf is False:
                    continue

                # Filter out raw coastline node points (coastline is a line geometry)
                if rec.get("POI_Subtype") == "Coastline" and rec.get("OSM_Element_Type") == "node":
                    continue

                raw_geom_str = rec.get("Raw_Geometry_JSON")
                geom_obj = None
                if raw_geom_str and isinstance(raw_geom_str, str):
                    try:
                        geom_obj = json.loads(raw_geom_str)
                    except Exception:
                        geom_obj = None

                lat = rec.get("Latitude")
                lon = rec.get("Longitude")
                props = cls._clean_properties(rec)

                # Export Line or Polygon POI feature if present
                if geom_obj and geom_obj.get("type") in ("Polygon", "MultiPolygon", "LineString", "MultiLineString"):
                    g_type = geom_obj.get("type")
                    feat_type = "OSM_POI_Polygon" if "Polygon" in g_type else "OSM_POI_Line"
                    props["Feature_Type"] = feat_type
                    features.append({
                        "type": "Feature",
                        "geometry": geom_obj,
                        "properties": props
                    })

                # Export POI Point Centroid (except for pure coastline ways without point significance)
                if lat is not None and lon is not None and not pd.isna(lat) and not pd.isna(lon):
                    if rec.get("POI_Subtype") != "Coastline":
                        props_point = dict(props)
                        props_point["Feature_Type"] = "OSM_POI"
                        features.append({
                            "type": "Feature",
                            "geometry": {
                                "type": "Point",
                                "coordinates": [float(lon), float(lat)]
                            },
                            "properties": props_point
                        })

        # 5. Focal SME Businesses (Feature_Type = "Focal_Business")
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
