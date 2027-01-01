from __future__ import annotations

from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from boring_button.places import (
    GOOGLE_FIELD_MASK,
    UNIFIED_ACTIVITY_TYPES,
    DemoPlacesClient,
    GooglePlacesClient,
    compute_bayesian_rating,
    evaluate_open_now,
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


def test_field_mask_stays_on_enterprise_sku_and_unified_types_within_limit() -> None:
    fields = set(GOOGLE_FIELD_MASK.split(","))
    # Omitting editorialSummary keeps billing at Enterprise SKU instead of Enterprise + Atmosphere
    assert "places.editorialSummary" not in fields
    assert "places.regularOpeningHours" in fields
    assert "places.utcOffsetMinutes" in fields
    assert len(UNIFIED_ACTIVITY_TYPES) <= 50
    assert len(UNIFIED_ACTIVITY_TYPES) == len(set(UNIFIED_ACTIVITY_TYPES))


def test_evaluate_open_now_daytime_overnight_and_24_7() -> None:
    # Wednesday 2026-01-07 18:00 UTC -> 10:00 PST (utc_offset=-480, Google day=3)
    wed_10am_pst = datetime(2026, 1, 7, 18, 0, tzinfo=timezone.utc)
    periods = [
        {"open": {"day": 3, "hour": 9, "minute": 0}, "close": {"day": 3, "hour": 17, "minute": 0}},
    ]
    assert evaluate_open_now(periods, -480, now_utc=wed_10am_pst) is True

    # Wednesday 2026-01-08 02:00 UTC -> Wednesday 18:00 PST (closed)
    wed_6pm_pst = datetime(2026, 1, 8, 2, 0, tzinfo=timezone.utc)
    assert evaluate_open_now(periods, -480, now_utc=wed_6pm_pst) is False

    # Overnight wraparound: Saturday 20:00 -> Sunday 02:00
    overnight = [
        {"open": {"day": 6, "hour": 20, "minute": 0}, "close": {"day": 0, "hour": 2, "minute": 0}},
    ]
    # Sunday 2026-01-11 09:00 UTC -> Sunday 01:00 PST (still open!)
    sun_1am_pst = datetime(2026, 1, 11, 9, 0, tzinfo=timezone.utc)
    assert evaluate_open_now(overnight, -480, now_utc=sun_1am_pst) is True

    # 24/7 venue (no close key)
    always_open = [{"open": {"day": 0, "hour": 0, "minute": 0}}]
    assert evaluate_open_now(always_open, -480, now_utc=wed_6pm_pst) is True

    # Missing hours or offset returns None
    assert evaluate_open_now(None, -480, now_utc=wed_10am_pst) is None
    assert evaluate_open_now(periods, None, now_utc=wed_10am_pst) is None


@pytest.mark.asyncio
async def test_google_places_search_nearby_makes_single_http_call() -> None:
    mock_resp = MagicMock()
    mock_resp.raise_for_status = MagicMock()
    mock_resp.json.return_value = {
        "places": [
            {
                "id": "ChIJ_single_1",
                "displayName": {"text": "City Lights Books"},
                "formattedAddress": "261 Columbus Ave, SF",
                "location": {"latitude": 37.7976, "longitude": -122.4066},
                "rating": 4.8,
                "userRatingCount": 4200,
                "primaryType": "book_store",
                "types": ["book_store"],
                "utcOffsetMinutes": -480,
                "regularOpeningHours": {
                    "periods": [{"open": {"day": 0, "hour": 0, "minute": 0}}]
                },
            }
        ]
    }
    mock_client = AsyncMock()
    mock_client.post.return_value = mock_resp
    mock_client.__aenter__.return_value = mock_client
    mock_client.__aexit__.return_value = None

    with patch("boring_button.places.httpx.AsyncClient", return_value=mock_client):
        gclient = GooglePlacesClient(api_key="test-key")
        activities = await gclient.search_nearby(lat=37.7749, lng=-122.4194, radius_km=10.0, available_minutes=120)

    assert mock_client.post.await_count == 1
    assert len(activities) == 1
    assert activities[0].open_now is True
    assert activities[0].utc_offset_minutes == -480


@pytest.mark.asyncio
async def test_google_geocode_prefers_nominatim_before_google_fallback() -> None:
    from boring_button.models import GeocodeResult

    osm_hit = [GeocodeResult(name="Seattle", address="Seattle, WA", lat=47.6062, lng=-122.3321)]
    mock_client = AsyncMock()

    with (
        patch("boring_button.places.nominatim_geocode", new=AsyncMock(return_value=osm_hit)),
        patch("boring_button.places.httpx.AsyncClient", return_value=mock_client),
    ):
        gclient = GooglePlacesClient(api_key="test-key", nominatim_first=True)
        results = await gclient.geocode("Seattle")

    assert results == osm_hit
    assert mock_client.post.await_count == 0
