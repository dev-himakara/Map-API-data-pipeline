import json
from pathlib import Path
from unittest.mock import MagicMock, patch
import geopandas as gpd
import pandas as pd
import pytest
import shapely.geometry as sg

from src.business_classifier import BusinessClassifier
from src.cache_manager import CacheManager
from src.config_loader import ConfigLoader
from src.gn_business_collector import GNBusinessCollector
from src.gn_business_summarizer import GNBusinessSummarizer
from src.google_places_client import GooglePlacesClient, PlacesRequestBudgetExceeded
from src.utils import setup_logger

logger = setup_logger("test_business_classification")


@pytest.fixture
def classifier():
    return BusinessClassifier(config_dir=Path("config"))


def test_classifier_rejects_non_tourism_retail_and_keeps_tourism_retail(classifier):
    pharmacy = {
        "id": "P_PHARM",
        "displayName": {"text": "City Pharmacy"},
        "primaryType": "pharmacy",
        "types": ["pharmacy", "health", "store"],
    }
    assert classifier.evaluate_place(pharmacy, "Retail_Handicrafts").accepted is False

    generic_motor = {
        "id": "P_MOTOR",
        "displayName": {"text": "David Pieris Motor Company (Pvt) Ltd"},
        "primaryType": "store",
        "types": ["store", "point_of_interest"],
    }
    assert classifier.evaluate_place(generic_motor, "Retail_Handicrafts").accepted is False

    surf_school_shop = {
        "id": "P_SURF",
        "displayName": {"text": "Blue Wave Surf School"},
        "primaryType": "sporting_goods_store",
        "types": ["sporting_goods_store", "store"],
    }
    res_surf = classifier.evaluate_place(surf_school_shop, "Retail_Handicrafts")
    assert res_surf.accepted is True
    assert res_surf.is_primary is True

    generic_rescue = {
        "id": "P_BATIK",
        "displayName": {"text": "Lanka Batik & Handicrafts"},
        "primaryType": "store",
        "types": ["store", "point_of_interest"],
    }
    res_batik = classifier.evaluate_place(generic_rescue, "Retail_Handicrafts")
    assert res_batik.accepted is True


def test_classifier_controls_multi_category_overlaps(classifier):
    resort = {
        "id": "P_RESORT",
        "displayName": {"text": "Ocean Bay Resort & Spa"},
        "primaryType": "resort_hotel",
        "types": ["resort_hotel", "hotel", "lodging", "restaurant", "spa", "store"],
    }
    acc = classifier.evaluate_place(resort, "Accommodation")
    fnb = classifier.evaluate_place(resort, "Food_Beverage")
    wel = classifier.evaluate_place(resort, "Wellness")
    ret = classifier.evaluate_place(resort, "Retail_Handicrafts")

    assert acc.accepted is True and acc.is_primary is True
    assert fnb.accepted is True and fnb.is_primary is False
    assert wel.accepted is True and wel.is_primary is False
    # Hotel with generic "store" must NOT leak into Retail_Handicrafts
    assert ret.accepted is False


def test_classifier_filters_landmarks_vs_tours_in_activity_tour(classifier):
    landmark = {
        "id": "P_HILL",
        "displayName": {"text": "Coconut Tree Hill, Mirissa"},
        "primaryType": "tourist_information_center",
        "types": ["tourist_information_center", "tourist_attraction"],
    }
    assert classifier.evaluate_place(landmark, "Activity_Tour").accepted is False

    whale_tour = {
        "id": "P_WHALE",
        "displayName": {"text": "Mirissa Whale Watching & Tours"},
        "primaryType": "tourist_information_center",
        "types": ["tourist_information_center", "tour_agency", "travel_agency"],
    }
    res = classifier.evaluate_place(whale_tour, "Activity_Tour")
    assert res.accepted is True


def test_resolve_primary_flags_enforces_single_primary_per_business(classifier):
    df = pd.DataFrame([
        {"Business_ID": "B1", "Business_Category": "Food_Beverage", "Is_Primary_Category": True},
        {"Business_ID": "B1", "Business_Category": "Accommodation", "Is_Primary_Category": True},
        {"Business_ID": "B2", "Business_Category": "Wellness", "Is_Primary_Category": True},
    ])
    resolved = classifier.resolve_primary_flags(df)
    b1_prim = resolved[(resolved["Business_ID"] == "B1") & (resolved["Is_Primary_Category"])]
    assert len(b1_prim) == 1
    # Accommodation outranks Food_Beverage in category_priority
    assert b1_prim["Business_Category"].iloc[0] == "Accommodation"


def test_config_loader_parses_included_and_excluded_types():
    loader = ConfigLoader()
    queries = {q.SME_Category: q for q in loader.load_category_queries()}
    assert "gift_shop" in queries["Retail_Handicrafts"].resolved_included_types()
    assert "pharmacy" in queries["Retail_Handicrafts"].resolved_excluded_types()
    assert "tour_agency" in queries["Activity_Tour"].resolved_included_types()


def test_google_places_client_sends_multi_included_and_excluded_types(tmp_path):
    cache_mgr = CacheManager(cache_dir=tmp_path / "cache")
    client = GooglePlacesClient(
        api_key="dummy-key",
        cache_manager=cache_mgr,
        logger=logger,
        request_delay_seconds=0.0,
    )

    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {
        "places": [{"id": "P1", "displayName": {"text": "Gift Shop"}, "location": {"latitude": 6.01, "longitude": 80.01}}],
        "nextPageToken": "tok-still-more",
    }

    with patch("src.google_places_client.requests.post", return_value=mock_resp) as mock_post, \
         patch("src.google_places_client.time.sleep", return_value=None):
        res = client.search_nearby(
            town_id="GN001",
            category="Retail_Handicrafts",
            lat=6.01,
            lon=80.01,
            radius_m=1500.0,
            included_types=["gift_shop", "jewelry_store"],
            excluded_types=["pharmacy", "supermarket"],
            resume=False,
            max_pages=1,
            tile_id="sub_0",
        )

    assert res["truncated"] is True
    sent_payload = mock_post.call_args.kwargs["json"]
    assert sent_payload["includedTypes"] == ["gift_shop", "jewelry_store"]
    assert sent_payload["excludedTypes"] == ["pharmacy", "supermarket"]
    assert cache_mgr.has_google_places_cache("GN001", "Retail_Handicrafts", tile_id="sub_0")


@pytest.mark.parametrize("status_code", [200, 503])
def test_google_places_does_not_exceed_budget_during_pagination_or_retry(tmp_path, status_code):
    cache = CacheManager(cache_dir=tmp_path / "cache")
    client = GooglePlacesClient("dummy-key", cache, logger, max_total_requests_per_run=1, strict=True)
    response = MagicMock(status_code=status_code)
    response.json.return_value = {"places": [], "nextPageToken": "more"}

    with patch("src.google_places_client.requests.post", return_value=response) as post, \
         patch("src.google_places_client.time.sleep"), \
         pytest.raises(PlacesRequestBudgetExceeded, match="Used 1"):
        client.search_nearby("GN001", "Accommodation", 6.01, 80.01, 1000, included_type="lodging")

    assert post.call_count == client.live_request_count == 1
    assert not cache.has_google_places_cache("GN001", "Accommodation")


def test_collector_subdivides_saturated_gn_and_deduplicates(tmp_path, monkeypatch):
    poly = sg.Polygon([(80.0, 6.0), (80.05, 6.0), (80.05, 6.05), (80.0, 6.05)])
    rep = poly.representative_point()
    gn_gdf = gpd.GeoDataFrame(
        [{
            "GN_Division_ID": "GN001",
            "GN_Division_Name": "GN One",
            "DS_Division_ID": "DS01",
            "DS_Division_Name": "DS One",
            "District_Name": "Matara",
            "GN_PointOnSurface_Lat": rep.y,
            "GN_PointOnSurface_Lon": rep.x,
            "geometry": poly,
        }],
        crs="EPSG:4326",
    )

    monkeypatch.chdir(tmp_path)
    cache_mgr = CacheManager(cache_dir=tmp_path / "cache")

    def fake_search_nearby(**kwargs):
        tile_id = kwargs.get("tile_id")
        if tile_id is None:
            return {
                "places": [
                    {
                        "id": "P_BASE",
                        "displayName": {"text": "Base Hotel"},
                        "primaryType": "hotel",
                        "types": ["hotel", "lodging"],
                        "location": {"latitude": 6.02, "longitude": 80.02},
                    },
                    {
                        "id": "P_NOISE",
                        "displayName": {"text": "City Hardware"},
                        "primaryType": "hardware_store",
                        "types": ["hardware_store", "store"],
                        "location": {"latitude": 6.02, "longitude": 80.02},
                    },
                ],
                "truncated": True,
            }
        return {
            "places": [
                {
                    "id": "P_BASE",  # duplicate across tile and base
                    "displayName": {"text": "Base Hotel"},
                    "primaryType": "hotel",
                    "types": ["hotel", "lodging"],
                    "location": {"latitude": 6.02, "longitude": 80.02},
                },
                {
                    "id": f"P_{tile_id}",
                    "displayName": {"text": f"Villa {tile_id}"},
                    "primaryType": "guest_house",
                    "types": ["guest_house", "lodging"],
                    "location": {"latitude": 6.03, "longitude": 80.03},
                },
            ],
            "truncated": False,
        }

    mock_client = MagicMock()
    mock_client.has_budget_remaining.return_value = True
    mock_client.search_nearby.side_effect = fake_search_nearby

    classifier = BusinessClassifier(config_dir=Path(__file__).resolve().parent.parent / "config")
    collector = GNBusinessCollector(
        places_client=mock_client,
        cache_manager=cache_mgr,
        logger=logger,
        classifier=classifier,
        subdivision_trigger_count=60,
        max_subdivision_depth=1,
    )

    progress = MagicMock()
    df, _ = collector.collect_and_assign_businesses(
        gn_gdf,
        category_queries=[{"SME_Category": "Accommodation", "Google_Included_Type": "lodging"}],
        resume=False,
        progress=progress,
    )
    assert progress.call_args_list[0].args == ("businesses",)
    assert progress.call_args_list[0].kwargs == {
        "gn_name": "GN One", "category": "Accommodation", "completed_gns": 0, "total_gns": 1,
    }
    assert progress.call_args_list[-1].args == ("organising_businesses",)

    # 1 base call + 4 quadrant calls
    assert mock_client.search_nearby.call_count == 5
    # P_NOISE rejected, P_BASE deduplicated, plus 4 unique tile villas = 5
    assert len(df) == 5
    assert "P_NOISE" not in set(df["Business_ID"])
    assert "Is_Primary_Category" in df.columns
    assert "Google_Primary_Type" in df.columns


def test_summarizer_deduplicates_total_business_count_across_categories(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    poly = sg.Polygon([(80.0, 6.0), (80.05, 6.0), (80.05, 6.05), (80.0, 6.05)])
    gn_gdf = gpd.GeoDataFrame(
        [{
            "GN_Division_ID": "GN001",
            "DS_Division_ID": "DS01",
            "geometry": poly,
        }],
        crs="EPSG:4326",
    )

    # B1 belongs to both Accommodation and Food_Beverage; B2 belongs only to Food_Beverage
    biz_df = pd.DataFrame([
        {"Business_ID": "B1", "Business_Category": "Accommodation", "GN_Division_ID": "GN001", "DS_Division_ID": "DS01"},
        {"Business_ID": "B1", "Business_Category": "Food_Beverage", "GN_Division_ID": "GN001", "DS_Division_ID": "DS01"},
        {"Business_ID": "B2", "Business_Category": "Food_Beverage", "GN_Division_ID": "GN001", "DS_Division_ID": "DS01"},
    ])

    summarizer = GNBusinessSummarizer()
    summary = summarizer.summarize_gn_businesses(gn_gdf, biz_df)
    rec = summary.iloc[0]

    assert rec["Business_Count_Accommodation"] == 1
    assert rec["Business_Count_Food_Beverage"] == 2
    # Distinct Business_ID count is 2 (B1, B2), NOT 3
    assert rec["Total_Business_Count"] == 2
    assert rec["Total_Business_Density"] == round(2 / float(rec["GN_Area_km2"]), 4)
