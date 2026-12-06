import math
from pathlib import Path
from datetime import datetime
from typing import Dict, Any, List, Optional, Tuple
import pandas as pd
import geopandas as gpd
import shapely.geometry as sg
from shapely.ops import nearest_points, transform
import pyproj

from src.utils import haversine_distance
from src.overpass_client import OverpassClient
from src.cache_manager import CacheManager


class GNAccessibilityAnalyzer:
    """
    Part D: Accessibility Data (OSM, GN-Scoped).
    Queries OSM for accessibility features per DS division, deduplicates opposite-direction
    bus stops, tests main road polygon intersection, handles railway station availability,
    and computes distances from GN division Point-On-Surface.
    """

    def __init__(
        self,
        overpass_client: OverpassClient,
        cache_manager: CacheManager,
        logger,
        projected_crs: str = "EPSG:5234"
    ):
        self.overpass_client = overpass_client
        self.cache_manager = cache_manager
        self.logger = logger
        self.projected_crs = projected_crs

    def fetch_ds_accessibility_osm(self, ds_row: pd.Series, resume: bool = True) -> Dict[str, Any]:
        """
        Executes a single Overpass QL query for all accessibility infrastructure within DS division boundary.
        """
        ds_id = ds_row["DS_Division_ID"]
        lat = ds_row["DS_PointOnSurface_Lat"]
        lon = ds_row["DS_PointOnSurface_Lon"]
        geom = ds_row["geometry"]

        # Approximate coverage radius for DS division
        transformer = pyproj.Transformer.from_crs("EPSG:4326", self.projected_crs, always_xy=True)
        rep_metric = sg.Point(transformer.transform(lon, lat))

        if isinstance(geom, sg.Polygon):
            coords = list(geom.exterior.coords)
        elif isinstance(geom, sg.MultiPolygon):
            coords = []
            for poly in geom.geoms:
                coords.extend(list(poly.exterior.coords))
        else:
            coords = list(geom.boundary.coords)

        max_dist_m = 0.0
        for cx, cy in coords:
            mx, my = transformer.transform(cx, cy)
            dist = rep_metric.distance(sg.Point(mx, my))
            if dist > max_dist_m:
                max_dist_m = dist

        radius_m = min(max(max_dist_m + 1000.0, 2000.0), 50000.0)

        # Build Overpass QL for accessibility features
        query = f"""[out:json][timeout:60];
(
  nwr["amenity"="bus_station"](around:{int(radius_m)},{lat},{lon});
  nwr["highway"="bus_stop"](around:{int(radius_m)},{lat},{lon});
  nwr["public_transport"="platform"](around:{int(radius_m)},{lat},{lon});
  way["highway"~"^(trunk|primary|secondary)$"](around:{int(radius_m)},{lat},{lon});
  nwr["railway"="station"](around:{int(radius_m)},{lat},{lon});
  nwr["amenity"="taxi"](around:{int(radius_m)},{lat},{lon});
);
out body geom qt;
"""
        cache_key = f"ds_accessibility_{ds_id}"
        return self.overpass_client.query_overpass(cache_key, query, resume=resume)

    def deduplicate_bus_stops(self, bus_stops: List[Dict[str, Any]], distance_threshold_m: float = 50.0) -> List[Dict[str, Any]]:
        """
        Deduplicates opposite-direction or duplicate bus stops having matching/similar names
        or close spatial proximity within distance_threshold_m (e.g. 50 meters).
        """
        if not bus_stops:
            return []

        clusters: List[List[Dict[str, Any]]] = []

        for stop in bus_stops:
            assigned = False
            slat = stop["lat"]
            slon = stop["lon"]

            for cluster in clusters:
                c_head = cluster[0]
                dist = haversine_distance(slat, slon, c_head["lat"], c_head["lon"])

                # Opposite-direction stops on same road segment lie within ~50m
                if dist <= distance_threshold_m:
                    cluster.append(stop)
                    assigned = True
                    break

            if not assigned:
                clusters.append([stop])

        deduped = [c[0] for c in clusters]
        return deduped

    def process_gn_accessibility(
        self,
        gn_gdf: gpd.GeoDataFrame,
        ds_gdf: gpd.GeoDataFrame,
        resume: bool = True,
        *,
        strict: bool = False,
    ) -> pd.DataFrame:
        """
        Computes accessibility summary metrics for each GN division.
        """
        gn_metric_gdf = gn_gdf.to_crs(self.projected_crs)

        summary_records: List[Dict[str, Any]] = []
        now_iso = datetime.now().isoformat()
        license_str = "ODbL 1.0"
        attr_text = "© OpenStreetMap contributors, available under the Open Database License (ODbL)"

        # Fetch accessibility OSM data per DS division
        ds_osm_cache: Dict[str, Dict[str, Any]] = {}
        for idx, ds_row in ds_gdf.iterrows():
            ds_id = ds_row["DS_Division_ID"]
            try:
                osm_data = self.fetch_ds_accessibility_osm(ds_row, resume=resume)
                ds_osm_cache[ds_id] = osm_data
            except Exception as e:
                if strict:
                    raise
                self.logger.error(f"Failed to fetch accessibility data for DS {ds_id}: {e}")
                ds_osm_cache[ds_id] = {"elements": []}

        for idx, gn_row in gn_gdf.iterrows():
            gn_id = gn_row["GN_Division_ID"]
            ds_id = gn_row["DS_Division_ID"]
            gn_lat = gn_row["GN_PointOnSurface_Lat"]
            gn_lon = gn_row["GN_PointOnSurface_Lon"]
            gn_geom = gn_row["geometry"]
            gn_metric_geom = gn_metric_gdf.loc[idx, "geometry"]
            gn_area_km2 = round(gn_metric_geom.area / 1e6, 4)
            if gn_area_km2 <= 0:
                gn_area_km2 = 0.0001

            osm_data = ds_osm_cache.get(ds_id, {"elements": []})
            elements = osm_data.get("elements", [])

            # Categorize features
            bus_stations = []
            bus_stops = []
            main_roads = []
            railway_stations = []
            taxi_stands = []

            for elem in elements:
                tags = elem.get("tags", {})
                etype = elem.get("type")

                # Extract location or representative point for OSM element
                if etype == "node":
                    elat, elon = elem.get("lat"), elem.get("lon")
                    egeom = sg.Point(elon, elat) if (elon is not None and elat is not None) else None
                elif etype in ("way", "relation") and "geometry" in elem:
                    coords = [(p["lon"], p["lat"]) for p in elem["geometry"]]
                    if len(coords) < 2:
                        continue
                    if coords[0] == coords[-1] and len(coords) >= 4:
                        egeom = sg.Polygon(coords)
                    else:
                        egeom = sg.LineString(coords)
                    rep = egeom.representative_point()
                    elat, elon = rep.y, rep.x
                else:
                    continue

                if not egeom:
                    continue

                # Check tags
                if tags.get("amenity") == "bus_station":
                    bus_stations.append({"lat": elat, "lon": elon, "geom": egeom, "name": tags.get("name", "")})
                elif tags.get("highway") == "bus_stop" or tags.get("public_transport") == "platform":
                    bus_stops.append({"lat": elat, "lon": elon, "geom": egeom, "name": tags.get("name", "")})
                elif tags.get("railway") == "station":
                    railway_stations.append({"lat": elat, "lon": elon, "geom": egeom, "name": tags.get("name", "")})
                elif tags.get("amenity") == "taxi":
                    taxi_stands.append({"lat": elat, "lon": elon, "geom": egeom, "name": tags.get("name", "")})

                if tags.get("highway") in ("trunk", "primary", "secondary"):
                    main_roads.append({"geom": egeom, "name": tags.get("name", "")})

            # 1. Deduplicate bus stops within GN division polygon
            gn_bus_stops = []
            for bs in bus_stops:
                if gn_geom.contains(bs["geom"]) or gn_geom.intersects(bs["geom"]):
                    gn_bus_stops.append(bs)

            deduped_bus_stops = self.deduplicate_bus_stops(gn_bus_stops, distance_threshold_m=50.0)
            bus_stop_count = len(deduped_bus_stops)
            bus_stop_density = round(bus_stop_count / gn_area_km2, 4)

            # 2. Main Road Intersection Check
            main_road_crosses = 0
            min_road_dist_m = float("inf")

            transformer = pyproj.Transformer.from_crs("EPSG:4326", self.projected_crs, always_xy=True)
            rep_gn_metric = transform(transformer.transform, sg.Point(gn_lon, gn_lat))

            for rd in main_roads:
                # Check spatial intersection
                if gn_geom.intersects(rd["geom"]) or gn_geom.crosses(rd["geom"]):
                    main_road_crosses = 1

                # Calculate geodesic / projected distance to road linestring
                try:
                    rd_metric = transform(transformer.transform, rd["geom"])
                    dist = rep_gn_metric.distance(rd_metric)
                    if dist < min_road_dist_m:
                        min_road_dist_m = dist
                except Exception as e:
                    self.logger.debug(f"Failed to calculate distance to road segment: {e}")

            dist_main_road_m = round(min_road_dist_m, 2) if min_road_dist_m != float("inf") else None

            # 3. Railway Station Availability & Distance
            has_railway = 1 if railway_stations else 0
            min_rail_dist_m = float("inf")
            if has_railway:
                for rs in railway_stations:
                    d = haversine_distance(gn_lat, gn_lon, rs["lat"], rs["lon"])
                    if d < min_rail_dist_m:
                        min_rail_dist_m = d

            dist_railway_m = round(min_rail_dist_m, 2) if (has_railway and min_rail_dist_m != float("inf")) else None

            # 4. Bus Station Distance
            min_bus_stn_dist_m = float("inf")
            for bstn in bus_stations:
                d = haversine_distance(gn_lat, gn_lon, bstn["lat"], bstn["lon"])
                if d < min_bus_stn_dist_m:
                    min_bus_stn_dist_m = d
            dist_bus_stn_m = round(min_bus_stn_dist_m, 2) if min_bus_stn_dist_m != float("inf") else None

            # 5. Taxi Stand Distance
            min_taxi_dist_m = float("inf")
            for ts in taxi_stands:
                d = haversine_distance(gn_lat, gn_lon, ts["lat"], ts["lon"])
                if d < min_taxi_dist_m:
                    min_taxi_dist_m = d
            dist_taxi_m = round(min_taxi_dist_m, 2) if min_taxi_dist_m != float("inf") else None

            # 6. Combined Transport_Access nearest distance & 2km/5km counts
            deduped_ds_bus_stops = self.deduplicate_bus_stops(bus_stops, distance_threshold_m=50.0)
            transport_points = bus_stations + deduped_ds_bus_stops + railway_stations + taxi_stands
            min_transport_dist_m = float("inf")
            transport_2km = 0
            transport_5km = 0
            for tp in transport_points:
                d = haversine_distance(gn_lat, gn_lon, tp["lat"], tp["lon"])
                if d < min_transport_dist_m:
                    min_transport_dist_m = d
                if d <= 2000.0:
                    transport_2km += 1
                if d <= 5000.0:
                    transport_5km += 1
            dist_transport_m = (
                round(min_transport_dist_m, 2) if min_transport_dist_m != float("inf") else None
            )

            rec = {
                "GN_Division_ID": gn_id,
                "DS_Division_ID": ds_id,
                "Distance_to_Nearest_Bus_Station_m": dist_bus_stn_m,
                "Bus_Stop_Count": bus_stop_count,
                "Bus_Stop_Density_per_km2": bus_stop_density,
                "Main_Road_Crosses_GN": main_road_crosses,
                "Distance_to_Nearest_Main_Road_m": dist_main_road_m,
                "Has_Railway_Station": has_railway,
                "Distance_to_Nearest_Railway_Station_m": dist_railway_m,
                "Distance_to_Nearest_Taxi_Stand_m": dist_taxi_m,
                "Distance_to_Nearest_Transport_Access_m": dist_transport_m,
                "Count_Transport_Access_within_2km": transport_2km,
                "Count_Transport_Access_within_5km": transport_5km,
                "OSM_Extraction_At": now_iso,
                "OSM_Data_License": license_str,
                "Attribution_Text": attr_text
            }
            summary_records.append(rec)

        summary_df = pd.DataFrame(summary_records)
        output_dir = Path("output")
        output_dir.mkdir(parents=True, exist_ok=True)
        csv_path = output_dir / "gn_accessibility_summary.csv"
        summary_df.to_csv(csv_path, index=False)

        self.logger.info(f"Saved GN accessibility summary to: {csv_path}")
        return summary_df
