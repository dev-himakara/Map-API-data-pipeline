import pytest
import pandas as pd
import numpy as np
from src.baseline_aggregator import (
    build_location_category_baseline_features,
    generate_data_dictionary,
    run_validation_checks,
    CANONICAL_CATEGORIES
)


@pytest.fixture
def mock_business_df():
    """Generates synthetic focal business records for testing aggregation."""
    records = []
    
    # Location T001: 12 Accommodation, 6 Food_Beverage, 2 Activity_Tour, 0 Wellness, 0 Retail_Handicrafts
    # Accommodation (12 records -> Quality "Good")
    for i in range(12):
        records.append({
            "Google_Place_ID": f"P_ACC_{i}",
            "Town_ID": "T001",
            "Tourism_Location_Label": "Mirissa",
            "District": "Matara",
            "SME_Category": "Accommodation",
            "Latitude": 5.945 + (i * 0.001),
            "Longitude": 80.455 + (i * 0.001),
            "Same_Type_Competitor_Count_2km": i,
            "Same_Type_Competitor_Count_5km": i + 2,
            "Distance_to_Bus_Station_m": 100.0 + (i * 10),
            "Distance_to_Main_Road_m": 50.0 + (i * 5),
            "Google_Rating": 4.0 if i % 2 == 0 else 4.5,
            "Google_Review_Count": 10 * (i + 1),
            "Spatial_Classification": "Inside_Boundary"
        })

    # Food_Beverage (6 records -> Quality "Limited")
    for i in range(6):
        records.append({
            "Google_Place_ID": f"P_FNB_{i}",
            "Town_ID": "T001",
            "Tourism_Location_Label": "Mirissa",
            "District": "Matara",
            "SME_Category": "Food_Beverage",
            "Latitude": 5.946 + (i * 0.001),
            "Longitude": 80.456 + (i * 0.001),
            "Same_Type_Competitor_Count_2km": 3,
            "Same_Type_Competitor_Count_5km": 5,
            "Distance_to_Bus_Station_m": 200.0,
            "Distance_to_Main_Road_m": 100.0,
            "Google_Rating": 4.2,
            "Google_Review_Count": 50,
            "Spatial_Classification": "Inside_Boundary"
        })

    # Activity_Tour (2 records -> Quality "Insufficient")
    for i in range(2):
        records.append({
            "Google_Place_ID": f"P_ACT_{i}",
            "Town_ID": "T001",
            "Tourism_Location_Label": "Mirissa",
            "District": "Matara",
            "SME_Category": "Activity_Tour",
            "Latitude": 5.947 + (i * 0.001),
            "Longitude": 80.457 + (i * 0.001),
            "Same_Type_Competitor_Count_2km": 1,
            "Same_Type_Competitor_Count_5km": 2,
            "Distance_to_Bus_Station_m": 300.0,
            "Distance_to_Main_Road_m": 150.0,
            "Google_Rating": None,  # Missing rating to test coverage rate
            "Google_Review_Count": None,
            "Spatial_Classification": "Inside_Boundary"
        })

    return pd.DataFrame(records)


@pytest.fixture
def mock_location_meta():
    """Generates synthetic location metadata dataframe with Boundary_Area_m2."""
    return pd.DataFrame([
        {
            "Town_ID": "T001",
            "Tourism_Location_Label": "Mirissa",
            "District": "Matara",
            "Boundary_Area_m2": 3000000.0  # 3.0 km2
        }
    ])


def test_build_location_category_baseline_features(mock_business_df, mock_location_meta):
    observed_df, full_grid_df = build_location_category_baseline_features(
        final_business_df=mock_business_df,
        location_meta_df=mock_location_meta
    )

    # 1. Row counts: 3 observed categories (ACC, FNB, ACT), 5 full grid categories
    assert len(observed_df) == 3
    assert len(full_grid_df) == 5

    # 2. Check Feature_Row_ID formatting
    acc_row = observed_df[observed_df["SME_Category"] == "Accommodation"].iloc[0]
    assert acc_row["Feature_Row_ID"] == "T001__Accommodation"
    assert acc_row["Existing_Business_Count"] == 12
    assert acc_row["Data_Quality_Flag"] == "Good"
    assert acc_row["Existing_Business_Density_Per_Km2"] == 4.0  # 12 / 3.0

    # 3. Check Limited quality flag for FNB
    fnb_row = observed_df[observed_df["SME_Category"] == "Food_Beverage"].iloc[0]
    assert fnb_row["Existing_Business_Count"] == 6
    assert fnb_row["Data_Quality_Flag"] == "Limited"

    # 4. Check Insufficient quality flag & null handling for ACT
    act_row = observed_df[observed_df["SME_Category"] == "Activity_Tour"].iloc[0]
    assert act_row["Existing_Business_Count"] == 2
    assert act_row["Data_Quality_Flag"] == "Insufficient"
    assert pd.isna(act_row["Avg_Google_Rating"])
    assert act_row["Google_Rating_Coverage_Rate"] == 0.0

    # 5. Check Ecosystem metrics
    # Total SMEs = 12 + 6 + 2 = 20
    # Diversity = 3 represented categories
    assert acc_row["Total_Eligible_Tourism_SME_Count"] == 20
    assert acc_row["Local_Tourism_Diversity"] == 3
    assert acc_row["Location_Data_Coverage_Rate"] == 0.6  # 3 / 5
    assert acc_row["Category_Share_In_Location"] == 0.6  # 12 / 20

    # 6. Check Category share sum across observed categories
    share_sum = observed_df["Category_Share_In_Location"].sum()
    assert abs(share_sum - 1.0) < 1e-6

    # 7. Check full grid zero-business categories (Wellness, Retail_Handicrafts)
    wel_row = full_grid_df[full_grid_df["SME_Category"] == "Wellness"].iloc[0]
    assert wel_row["Existing_Business_Count"] == 0
    assert wel_row["Category_Representation_Flag"] == False
    assert wel_row["Data_Quality_Flag"] == "Insufficient"
    assert pd.isna(wel_row["Avg_Distance_To_Nearest_Bus_Station_m"])
    assert wel_row["Bus_Station_Distance_Coverage_Rate"] == 0.0


def test_data_dictionary_generation():
    dict_df = generate_data_dictionary()
    assert not dict_df.empty
    assert "Column_Name" in dict_df.columns
    assert "Intended_DSS_Use" in dict_df.columns

    # Verify descriptive warning is in data dictionary for rating/reviews
    rating_row = dict_df[dict_df["Column_Name"] == "Avg_Google_Rating"].iloc[0]
    assert "not recommended as a direct pre-launch predictive feature" in rating_row["Intended_DSS_Use"]
