from src.config_loader import ConfigLoader


def test_config_loader():
    loader = ConfigLoader()
    assert "categories" in loader.category_mapping
    assert "api" in loader.settings
    assert "sri_lanka_operational_bbox" in loader.settings
