from __future__ import annotations

import pytest

from boring_button.places import (
    DemoPlacesClient,
    compute_bayesian_rating,
    haversine_km,
    parse_google_place,
)


def test_haversine_km_accuracy() -> None:
    # SF to Oakland is roughly 13-14 km
    dist = haversine_km(37.7749, -122.4194, 37.8044, -122.2712)
    assert 12.0 < dist < 15.0
    assert haversine_km(37.7749, -122.4194, 37.7749, -122.4194) == pytest.approx(0.0, abs=1e-6)


def test_bayesian_rating_penalizes_tiny_review_counts() -> None:
    few_reviews = compute_bayesian_rating(5.0, 2)
    many_reviews = compute_bayesian_rating(4.8, 1200)
    assert many_reviews > few_reviews


def test_parse_google_place_extracts_fields() -> None:
    raw = {
        "id": "ChIJ_test_123",
        "displayName": {"text": "Exploratorium"},
        "formattedAddress": "Pier 15, San Francisco, CA",
        "location": {"latitude": 37.8017, "longitude": -122.3973},
        "rating": 4.7,
        "userRatingCount": 14500,
        "priceLevel": "PRICE_LEVEL_MODERATE",
        "primaryType": "museum",
        "primaryTypeDisplayName": {"text": "Science Museum"},
        "types": ["museum", "tourist_attraction"],
        "currentOpeningHours": {"openNow": True},
        "editorialSummary": {"text": "Hands-on science and perception museum."},
        "googleMapsUri": "https://maps.google.com/?cid=123",
        "websiteUri": "https://www.exploratorium.edu",
    }
    act = parse_google_place(raw, origin_lat=37.7749, origin_lng=-122.4194)
    assert act is not None
    assert act.place_id == "ChIJ_test_123"
    assert act.name == "Exploratorium"
    assert act.price_level == 2
    assert act.open_now is True
    assert "arts_culture" in act.vibes
    assert act.estimated_duration_min == 120
    assert act.distance_km is not None and 2.5 < act.distance_km < 5.0
    assert act.source == "google_places"


@pytest.mark.asyncio
async def test_demo_places_client_returns_anchored_activities() -> None:
    client = DemoPlacesClient()
    nyc = await client.search_nearby(lat=40.7128, lng=-74.0060, radius_km=10.0, available_minutes=90)
    sf = await client.search_nearby(lat=37.7749, lng=-122.4194, radius_km=10.0, available_minutes=90)
    assert len(nyc) >= 15
    assert all(a.source == "demo" for a in nyc)
    assert all(a.distance_km is not None for a in nyc)
    assert {a.place_id for a in nyc}.isdisjoint({a.place_id for a in sf})
