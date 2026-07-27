from src.competitor_calculator import CompetitorCalculator


def test_competitor_counts_balltree():
    # Synthetic cluster: 3 Accommodation businesses within 1km of each other, 1 far away (10km)
    records = [
        {"SME_Category": "Accommodation", "Latitude": 6.1395, "Longitude": 80.1023},  # Point A
        {"SME_Category": "Accommodation", "Latitude": 6.1400, "Longitude": 80.1030},  # ~100m from A
        {"SME_Category": "Accommodation", "Latitude": 6.1450, "Longitude": 80.1050},  # ~700m from A
        {"SME_Category": "Accommodation", "Latitude": 6.2500, "Longitude": 80.2000},  # ~16km from A (Far)
        {"SME_Category": "Food_Beverage", "Latitude": 6.1395, "Longitude": 80.1023},   # Same location, different category
    ]

    res = CompetitorCalculator.compute_competitor_counts(records)

    # Point A should have 2 competitors in same category within 2km and 5km
    assert res[0]["Same_Type_Competitor_Count_2km"] == 2
    assert res[0]["Same_Type_Competitor_Count_5km"] == 2

    # Point 3 (Far) should have 0 competitors
    assert res[3]["Same_Type_Competitor_Count_2km"] == 0
    assert res[3]["Same_Type_Competitor_Count_5km"] == 0

    # Food_Beverage should have 0 competitors (only 1 business in that category)
    assert res[4]["Same_Type_Competitor_Count_2km"] == 0
