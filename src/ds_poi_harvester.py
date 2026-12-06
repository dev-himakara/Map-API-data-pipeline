import json
import re
import yaml
from pathlib import Path
from datetime import datetime
from typing import Dict, Any, List, Optional, Tuple
import pandas as pd
import geopandas as gpd
import shapely.geometry as sg
from shapely.ops import transform, unary_union
import pyproj

from src.overpass_client import OverpassClient
from src.cache_manager import CacheManager


class DSPOIHarvester:
    """
    Part E: POI and Attraction Data (OSM, DS-Scoped).
    Queries OSM once per DS division, strictly classifies features into the 4 attraction groups
    (Coastal_Asset, Nature_Asset, Cultural_Attraction, Tourism_Activity), excludes Visitor_Amenity
    and Transport_Access, computes POI Point-On-Surface & equal-area POI_Area_km2, and determines
    Primary_GN_Division_ID and Intersecting_GN_Divisions_JSON.
    """

    ALLOWED_GROUPS = {"Coastal_Asset", "Nature_Asset", "Cultural_Attraction", "Tourism_Activity"}

    def __init__(
        self,
        overpass_client: OverpassClient,
        cache_manager: CacheManager,
        logger,
        taxonomy_yaml_path: Path = Path("config/osm_poi_taxonomy.yaml"),
        projected_crs: str = "EPSG:5234"
    ):
        self.overpass_client = overpass_client
        self.cache_manager = cache_manager
        self.logger = logger
        self.projected_crs = projected_crs

        with open(taxonomy_yaml_path, "r", encoding="utf-8") as f:
            self.taxonomy_cfg = yaml.safe_load(f).get("taxonomy", {})

    def classify_element(self, tags: Dict[str, str]) -> Optional[Tuple[str, str]]:
        """
        Matches element tags against taxonomy rules.
        Returns (POI_Group, POI_Subtype) if matched and in ALLOWED_GROUPS, else None.
        """
        for group, subtypes in self.taxonomy_cfg.items():
            if group not in self.ALLOWED_GROUPS:
                continue

            for st_name, st_spec in subtypes.items():
                keys = st_spec.get("keys", {})
                if keys:
                    all_matched = True
                    for k, vals in keys.items():
                        if k not in tags or tags[k] not in vals:
                            all_matched = False
                            break

                    if all_matched:
                        return group, st_name

                # Check wildcard keys
                wks = st_spec.get("wildcard_keys", [])
                for wk in wks:
                    if wk in tags:
                        return group, st_name

        return None

    def build_ds_overpass_query(self, lat: float, lon: float, radius_m: float) -> str:
        """Constructs fast, key-grouped Overpass query covering taxonomy features using full geometry output."""
        key_vals: Dict[str, set] = {}
        wildcard_keys: set = set()

        for group in self.ALLOWED_GROUPS:
            subtypes = self.taxonomy_cfg.get(group, {})
            for st_name, st_spec in subtypes.items():
                keys = st_spec.get("keys", {})
                for k, vals in keys.items():
                    if k not in key_vals:
                        key_vals[k] = set()
                    key_vals[k].update(vals)
                for wk in st_spec.get("wildcard_keys", []):
                    wildcard_keys.add(wk)

        clauses = []
        for k in sorted(key_vals.keys()):
            if k in wildcard_keys:
                continue
            vals = sorted(key_vals[k])
            if len(vals) == 1:
                clauses.append(f'nwr["{k}"="{vals[0]}"](around:{int(radius_m)},{lat},{lon});')
            elif len(vals) > 1:
                escaped = "|".join(re.escape(v) for v in vals)
                clauses.append(f'nwr["{k}"~"^({escaped})$"](around:{int(radius_m)},{lat},{lon});')
        for wk in sorted(wildcard_keys):
            clauses.append(f'nwr["{wk}"](around:{int(radius_m)},{lat},{lon});')

        query_body = "\n  ".join(clauses)
        timeout = getattr(self.overpass_client, "timeout_seconds", 90)
        full_query = f"""[out:json][timeout:{timeout}];
(
  {query_body}
);
out geom qt;
"""
        return full_query

    @staticmethod
    def _coords_to_geom(coords: List[Tuple[float, float]]) -> Optional[sg.base.BaseGeometry]:
        if len(coords) < 2:
            return None
        if len(coords) >= 4 and coords[0] == coords[-1]:
            poly = sg.Polygon(coords)
            if not poly.is_valid:
                poly = poly.buffer(0)
            return poly if not poly.is_empty else None
        return sg.LineString(coords)

    def _extract_element_geometry(
        self,
        elem: Dict[str, Any],
        transformer_to_metric: pyproj.Transformer,
    ) -> Tuple[Optional[sg.base.BaseGeometry], Optional[float], Optional[float], Optional[float]]:
        """
        Extracts Shapely geometry, representative (lat, lon) Point-On-Surface,
        and equal-area km^2 (for polygonal features) from an OSM element.
        """
        elem_type = elem.get("type", "node")
        poi_geom: Optional[sg.base.BaseGeometry] = None

        if elem_type == "node":
            lat, lon = elem.get("lat"), elem.get("lon")
            if lat is not None and lon is not None:
                poi_geom = sg.Point(float(lon), float(lat))
        elif elem_type in ("way", "relation"):
            if "geometry" in elem and isinstance(elem["geometry"], list):
                coords = [(float(p["lon"]), float(p["lat"])) for p in elem["geometry"] if "lon" in p and "lat" in p]
                poi_geom = self._coords_to_geom(coords)
            elif "members" in elem and isinstance(elem["members"], list):
                member_geoms = []
                for m in elem["members"]:
                    m_geom_pts = m.get("geometry")
                    if isinstance(m_geom_pts, list) and len(m_geom_pts) >= 2:
                        m_coords = [(float(p["lon"]), float(p["lat"])) for p in m_geom_pts if "lon" in p and "lat" in p]
                        mg = self._coords_to_geom(m_coords)
                        if mg is not None:
                            member_geoms.append(mg)
                if member_geoms:
                    poi_geom = unary_union(member_geoms)

            if poi_geom is None:
                center = elem.get("center")
                if center and "lat" in center and "lon" in center:
                    poi_geom = sg.Point(float(center["lon"]), float(center["lat"]))

        if poi_geom is None or poi_geom.is_empty:
            return None, None, None, None

        rep_pt = poi_geom if isinstance(poi_geom, sg.Point) else poi_geom.representative_point()
        rep_lat, rep_lon = float(rep_pt.y), float(rep_pt.x)

        poi_area_km2 = None
        if poi_geom.area > 0:
            try:
                geom_metric = transform(transformer_to_metric.transform, poi_geom)
                poi_area_km2 = round(float(geom_metric.area) / 1e6, 6)
            except Exception:
                poi_area_km2 = None

        return poi_geom, rep_lat, rep_lon, poi_area_km2

    def harvest_ds_pois(
        self,
        ds_gdf: gpd.GeoDataFrame,
        gn_gdf: gpd.GeoDataFrame,
        resume: bool = True
    ) -> pd.DataFrame:
        """
        Harvests DS division level POIs, computes Point-On-Surface & area, and assigns GN divisions.
        """
        transformer_to_metric = pyproj.Transformer.from_crs("EPSG:4326", self.projected_crs, always_xy=True)

        poi_records: List[Dict[str, Any]] = []
        seen_uids = set()
        now_iso = datetime.now().isoformat()

        gn_metric_gdf = gn_gdf.to_crs(self.projected_crs)

        for idx, ds_row in ds_gdf.iterrows():
            ds_id = ds_row["DS_Division_ID"]
            ds_lat = ds_row["DS_PointOnSurface_Lat"]
            ds_lon = ds_row["DS_PointOnSurface_Lon"]

            # Filter GN divisions in this DS
            sub_gn = gn_gdf[gn_gdf["DS_Division_ID"] == ds_id]
            if sub_gn.empty:
                sub_gn = gn_gdf

            # Bounded Overpass query per DS division for tourist attractions
            # Future evaluation: assess whether a DS-geometry-derived query radius or
            # polygon-query strategy improves coverage over the current 15 km DS-centric harvesting radius.
            query_str = self.build_ds_overpass_query(ds_lat, ds_lon, 15000.0)
            cache_key = f"ds_poi_attractions_{ds_id}"

            osm_data = self.overpass_client.query_overpass(cache_key, query_str, resume=resume)

            elements = osm_data.get("elements", [])
            self.logger.info(f"DS {ds_id}: retrieved {len(elements)} raw OSM attraction elements.")

            for elem in elements:
                elem_type = elem.get("type", "node")
                elem_id = elem.get("id")
                osm_uid = f"{elem_type}_{elem_id}"

                if osm_uid in seen_uids:
                    continue

                tags = elem.get("tags", {})
                classification = self.classify_element(tags)
                if not classification:
                    continue

                poi_group, poi_subtype = classification
                poi_name = tags.get("name", tags.get("name:en", f"Unnamed {poi_subtype}"))

                # Determine location, full geometry, and representative Point-On-Surface
                geom_type = elem_type
                poi_geom, rep_lat, rep_lon, poi_area_km2 = self._extract_element_geometry(
                    elem, transformer_to_metric
                )

                if rep_lat is None or rep_lon is None:
                    continue

                rep_point_geom = sg.Point(rep_lon, rep_lat)

                # Point-in-Polygon check to find Primary_GN_Division_ID
                primary_gn_id = None
                intersecting_gns = []

                for gidx, grow in sub_gn.iterrows():
                    gn_geom = grow["geometry"]
                    gn_id = grow["GN_Division_ID"]

                    if gn_geom.contains(rep_point_geom) or gn_geom.intersects(rep_point_geom):
                        if primary_gn_id is None:
                            primary_gn_id = gn_id
                        intersecting_gns.append(gn_id)
                    elif poi_geom and gn_geom.intersects(poi_geom):
                        intersecting_gns.append(gn_id)

                if primary_gn_id is None:
                    # Snap to nearest GN
                    min_d = float("inf")
                    for gidx, grow in sub_gn.iterrows():
                        d = rep_point_geom.distance(grow["geometry"])
                        if d < min_d:
                            min_d = d
                            primary_gn_id = grow["GN_Division_ID"]

                if primary_gn_id and primary_gn_id not in intersecting_gns:
                    intersecting_gns.append(primary_gn_id)

                seen_uids.add(osm_uid)

                rec = {
                    "OSM_Element_Type": elem_type,
                    "OSM_Element_ID": elem_id,
                    "OSM_UID": osm_uid,
                    "POI_Name": poi_name,
                    "POI_Group": poi_group,
                    "POI_Subtype": poi_subtype,
                    "POI_PointOnSurface_Lat": round(rep_lat, 6),
                    "POI_PointOnSurface_Lon": round(rep_lon, 6),
                    "POI_Area_km2": poi_area_km2,
                    "Geometry_Type": geom_type,
                    "Primary_GN_Division_ID": primary_gn_id,
                    "Intersecting_GN_Divisions_JSON": json.dumps(intersecting_gns),
                    "DS_Division_ID": ds_id,
                    "Raw_OSM_Tags_JSON": json.dumps(tags, ensure_ascii=False),
                    "OSM_Extraction_At": now_iso,
                    "OSM_Data_License": "ODbL 1.0",
                    "Attribution_Text": "© OpenStreetMap contributors, available under the Open Database License (ODbL)"
                }
                poi_records.append(rec)

        poi_cols = [
            "OSM_Element_Type", "OSM_Element_ID", "OSM_UID", "POI_Name",
            "POI_Group", "POI_Subtype", "POI_PointOnSurface_Lat",
            "POI_PointOnSurface_Lon", "POI_Area_km2", "Geometry_Type",
            "Primary_GN_Division_ID", "Intersecting_GN_Divisions_JSON",
            "DS_Division_ID", "Raw_OSM_Tags_JSON", "OSM_Extraction_At",
            "OSM_Data_License", "Attribution_Text",
        ]
        poi_master_df = pd.DataFrame(poi_records, columns=poi_cols)
        output_dir = Path("output")
        output_dir.mkdir(parents=True, exist_ok=True)
        csv_path = output_dir / "ds_poi_attraction_master.csv"
        poi_master_df.to_csv(csv_path, index=False)

        self.logger.info(f"Saved {len(poi_master_df)} DS-scoped attraction POIs to: {csv_path}")
        return poi_master_df
