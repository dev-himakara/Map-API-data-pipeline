"""
Field masks for Google Places API (New).

COST CONTROL RULES:
- Use named field masks.
- Do NOT request reviews, review text, photos, opening hours, editorial summaries, or "*" field masks.
- Billing Tiers:
  - Id, Location, DisplayName, PrimaryType, Types, FormattedAddress -> Basic / Essentials
  - Rating, UserRatingCount -> Atmosphere / Pro Tier (warn user before execution if enabled)
"""

# Nearby Search field mask for tourism SME discovery
PLACES_NEARBY_SEARCH_MASK = (
    "places.id,"
    "places.displayName,"
    "places.formattedAddress,"
    "places.location,"
    "places.primaryType,"
    "places.types,"
    "places.rating,"
    "places.userRatingCount,"
    "nextPageToken"
)

# Minimal field mask if rating/userRatingCount are omitted to reduce cost
PLACES_NEARBY_SEARCH_BASIC_MASK = (
    "places.id,"
    "places.displayName,"
    "places.formattedAddress,"
    "places.location,"
    "places.primaryType,"
    "places.types,"
    "nextPageToken"
)

# Field mask for transit / bus station search
PLACES_BUS_STATION_MASK = (
    "places.id,"
    "places.displayName,"
    "places.location,"
    "places.formattedAddress"
)
