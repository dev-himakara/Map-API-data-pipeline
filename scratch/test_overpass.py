import requests
import json
from pathlib import Path

q = """[out:json][timeout:30];
(
  nwr["natural"~"bay|beach|cave_entrance|coastline|peak|waterfall|wetland|wood"](around:15000, 5.97, 80.42);
  nwr["tourism"~"attraction|artwork|camp_site|caravan_site|gallery|guide|information|museum|viewpoint"](around:15000, 5.97, 80.42);
  nwr["leisure"~"park|nature_reserve|garden|water_park|adventure_park"](around:15000, 5.97, 80.42);
  nwr["amenity"="place_of_worship"](around:15000, 5.97, 80.42);
  nwr["historic"](around:15000, 5.97, 80.42);
  nwr["sport"~"surfing|scuba_diving|kitesurfing|waterski|sailing|windsurfing"](around:15000, 5.97, 80.42);
);
out center qt;
"""

headers = {"User-Agent": "TourismSMEDataCollector/1.0 (Undergraduate Research Project)"}

endpoints = [
    "https://overpass-api.de/api/interpreter",
    "https://overpass.kumi.systems/api/interpreter",
    "https://overpass.private.coffee/api/interpreter"
]

data = None
for ep in endpoints:
    try:
        print(f"Fetching from {ep}...")
        res = requests.post(ep, data={'data': q}, headers=headers, timeout=30)
        if res.status_code == 200:
            data = res.json()
            print("SUCCESS! Elements fetched:", len(data.get('elements', [])))
            break
        else:
            print(f"HTTP {res.status_code}")
    except Exception as e:
        print(f"Error: {e}")

if data and data.get("elements"):
    cache_dir = Path("cache/osm_roads/ds_poi_attractions_LK3203")
    cache_dir.mkdir(parents=True, exist_ok=True)
    cache_file = cache_dir / "overpass_roads.json"
    with open(cache_file, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    print(f"Saved {len(data['elements'])} elements to cache: {cache_file}")
else:
    print("Failed to fetch data from all endpoints.")
