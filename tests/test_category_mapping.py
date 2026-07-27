from src.validator import DataValidator
from src.config_loader import ConfigLoader


def test_keyword_exclusion_flagging():
    validator = DataValidator(
        category_mapping={},
        exclusion_keywords=["bank", "pharmacy", "school", "hospital"]
    )

    records = [
        {"Business_Name": "Commercial Bank Hikkaduwa", "Town_ID": "T001", "Latitude": 6.1, "Longitude": 80.1},
        {"Business_Name": "Sun & Surf Villa", "Town_ID": "T001", "Latitude": 6.1, "Longitude": 80.1},
    ]

    _, cleaned, review_queue = validator.validate_and_flag(records, towns_map={})

    assert len(review_queue) >= 1
    flagged_names = [q["Business_Name"] for q in review_queue]
    assert "Commercial Bank Hikkaduwa" in flagged_names

    # Cleaned list should exclude the non-tourism bank
    cleaned_names = [c["Business_Name"] for c in cleaned]
    assert "Sun & Surf Villa" in cleaned_names
    assert "Commercial Bank Hikkaduwa" not in cleaned_names


def test_config_loader():
    loader = ConfigLoader()
    assert "categories" in loader.category_mapping
    assert "api" in loader.settings
