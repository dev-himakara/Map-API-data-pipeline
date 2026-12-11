"""Field masks that keep Google Places Nearby Search (New) at the Pro tier."""

# Nearby Search field mask for tourism SME discovery
PLACES_NEARBY_SEARCH_MASK = (
    "places.id,"
    "places.displayName,"
    "places.formattedAddress,"
    "places.location,"
    "places.primaryType,"
    "places.types"
)

# Field mask for transit / bus station search
PLACES_BUS_STATION_MASK = (
    "places.id,"
    "places.displayName,"
    "places.location,"
    "places.formattedAddress"
)
