from typing import Dict, Any, List, Optional
import shapely.geometry as sg
from shapely.ops import transform
import pyproj

from src.utils import haversine_distance


class RoadDistanceCalculator:
    """
    Calculates shortest metric distance from each business to nearest main road
    using OpenStreetMap road geometries, Shapely, and Sri Lanka Projected CRS (EPSG:5234).
    """

    def __init__(self, projected_crs: str = "EPSG:5234"):
        self.projected_crs = projected_crs
        # Transformer from WGS84 (EPSG:4326) to Sri Lanka Metric Grid (EPSG:5234)
        self.transformer = pyproj.Transformer.from_crs("EPSG:4326", projected_crs, always_xy=True)

    def parse_osm_roads_to_lines(self, overpass_json: Dict[str, Any]) -> List[sg.LineString]:
        """Converts raw Overpass elements (nodes and ways) into Shapely LineStrings."""
        elements = overpass_json.get("elements", [])
        
        # Build node coordinate lookup table: node_id -> (lon, lat)
        nodes: Dict[int, tuple] = {}
        for elem in elements:
            if elem.get("type") == "node":
                node_id = elem.get("id")
                lat = elem.get("lat")
                lon = elem.get("lon")
                if node_id and lat is not None and lon is not None:
                    nodes[node_id] = (lon, lat)

        # Build LineStrings from ways
        lines: List[sg.LineString] = []
        for elem in elements:
            if elem.get("type") == "way":
                way_nodes = elem.get("nodes", [])
                coords = [nodes[nid] for nid in way_nodes if nid in nodes]
                if len(coords) >= 2:
                    lines.append(sg.LineString(coords))

        return lines

    def calculate_road_distance(
        self,
        business_lat: float,
        business_lon: float,
        overpass_json: Dict[str, Any]
    ) -> Optional[float]:
        """
        Calculates shortest distance in meters from business location to nearest OSM main road.
        """
        if business_lat is None or business_lon is None:
            return None

        lines = self.parse_osm_roads_to_lines(overpass_json)
        if not lines:
            return None

        try:
            # MultiLineString of all main road segments in WGS84
            multi_line_wgs84 = sg.MultiLineString(lines)
            
            # Project business point and road lines to Sri Lanka Metric CRS (EPSG:5235)
            # pyproj transformer expects (lon, lat)
            bx, by = self.transformer.transform(business_lon, business_lat)
            business_point_proj = sg.Point(bx, by)

            def project_coords(x, y, z=None):
                return self.transformer.transform(x, y)

            multi_line_proj = transform(project_coords, multi_line_wgs84)
            
            # Shortest planar distance in meters
            dist_m = business_point_proj.distance(multi_line_proj)
            return round(dist_m, 2)

        except Exception:
            # Fallback geodesic node sampling if geometry transformation fails
            return self._fallback_geodesic_distance(business_lat, business_lon, overpass_json)

    def _fallback_geodesic_distance(
        self,
        business_lat: float,
        business_lon: float,
        overpass_json: Dict[str, Any]
    ) -> Optional[float]:
        """Fallback: calculates minimum Haversine distance to any road node."""
        elements = overpass_json.get("elements", [])
        min_dist = float("inf")

        for elem in elements:
            if elem.get("type") == "node":
                lat = elem.get("lat")
                lon = elem.get("lon")
                if lat is not None and lon is not None:
                    dist = haversine_distance(business_lat, business_lon, lat, lon)
                    if dist < min_dist:
                        min_dist = dist

        return round(min_dist, 2) if min_dist != float("inf") else None
