from src.validator import DataValidator


def test_global_deduplication():
    records = [
        {"Google_Place_ID": "ChIJ123", "Business_Name": "Hotel Alpha"},
        {"Google_Place_ID": "ChIJ456", "Business_Name": "Hotel Beta"},
        {"Google_Place_ID": "ChIJ123", "Business_Name": "Hotel Alpha Duplicate"},  # Duplicate
    ]

    validator = DataValidator(category_mapping={})
    deduped = validator.deduplicate_global(records)

    assert len(deduped) == 2
    place_ids = [r["Google_Place_ID"] for r in deduped]
    assert place_ids == ["ChIJ123", "ChIJ456"]
