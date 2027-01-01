from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from boring_button.app import create_app
from boring_button.config import Settings


def _make_client(tmp_path: Path) -> TestClient:
    settings = Settings(
        google_places_api_key="",
        boring_button_db_path=str(tmp_path / "test.db"),
    )
    app = create_app(settings=settings)
    return TestClient(app)


def test_status_and_frontend_served(tmp_path: Path) -> None:
    client = _make_client(tmp_path)
    res = client.get("/api/status")
    assert res.status_code == 200
    body = res.json()
    assert body["source_mode"] == "demo"
    assert len(body["vibes"]) == 12

    index = client.get("/")
    assert index.status_code == 200
    assert "Boring Button" in index.text


def test_suggest_feedback_and_profile_loop(tmp_path: Path) -> None:
    client = _make_client(tmp_path)

    # 1. Press the button
    suggest_res = client.post(
        "/api/suggest",
        json={
            "profile_id": "default",
            "lat": 37.7749,
            "lng": -122.4194,
            "radius_km": 8.0,
            "available_minutes": 90,
            "min_rating": 4.2,
            "adventure": 0.35,
        },
    )
    assert suggest_res.status_code == 200
    suggestion = suggest_res.json()
    place_id = suggestion["activity"]["place_id"]
    assert suggestion["candidates_considered"] > 0
    assert len(suggestion["reasons"]) >= 2

    # 2. Submit positive feedback
    fb_res = client.post(
        "/api/feedback",
        json={
            "profile_id": "default",
            "place_id": place_id,
            "action": "lets_go",
            "available_minutes": 90,
            "distance_km": suggestion["activity"]["distance_km"] or 1.5,
        },
    )
    assert fb_res.status_code == 200
    assert fb_res.json()["total_interactions"] == 1

    # 3. Inspect profile
    prof_res = client.get("/api/profiles/default")
    assert prof_res.status_code == 200
    prof = prof_res.json()
    assert prof["total_interactions"] == 1
    assert len(prof["recent_history"]) == 1
    assert prof["recent_history"][0]["place_id"] == place_id

    # 4. Press again excluding the first place
    second_res = client.post(
        "/api/suggest",
        json={
            "profile_id": "default",
            "lat": 37.7749,
            "lng": -122.4194,
            "radius_km": 8.0,
            "available_minutes": 90,
            "exclude_place_ids": [place_id],
        },
    )
    assert second_res.status_code == 200
    assert second_res.json()["activity"]["place_id"] != place_id

    # 5. Reset profile
    reset_res = client.post("/api/profiles/default/reset")
    assert reset_res.status_code == 200
    assert reset_res.json()["total_interactions"] == 0


def test_create_second_profile_and_geocode(tmp_path: Path) -> None:
    client = _make_client(tmp_path)

    create_res = client.post("/api/profiles", json={"profile_id": "partner", "name": "Partner"})
    assert create_res.status_code == 200
    assert create_res.json()["profile_id"] == "partner"

    profiles = client.get("/api/profiles").json()
    ids = {p["profile_id"] for p in profiles}
    assert {"default", "partner"}.issubset(ids)

    geo = client.get("/api/geocode", params={"q": "Austin"})
    assert geo.status_code == 200
    results = geo.json()
    assert len(results) >= 1
    assert "Austin" in results[0]["name"]


def test_strict_filtering_for_open_now_rating_and_duration(tmp_path: Path) -> None:
    from boring_button.models import Activity, GeocodeResult
    from boring_button.service import BoringButtonService

    class StaticProvider:
        async def search_nearby(self, lat: float, lng: float, radius_km: float, available_minutes: int) -> list[Activity]:
            return [
                Activity(
                    place_id="closed_great",
                    name="Closed Spot",
                    lat=lat,
                    lng=lng,
                    rating=4.9,
                    user_rating_count=1000,
                    bayesian_rating=4.88,
                    vibes=["arts_culture"],
                    estimated_duration_min=60,
                    open_now=False,
                ),
                Activity(
                    place_id="unknown_hours",
                    name="Unknown Hours Spot",
                    lat=lat,
                    lng=lng,
                    rating=4.9,
                    user_rating_count=1000,
                    bayesian_rating=4.88,
                    vibes=["arts_culture"],
                    estimated_duration_min=60,
                    open_now=None,
                ),
                Activity(
                    place_id="unrated_open",
                    name="Unrated Open Spot",
                    lat=lat,
                    lng=lng,
                    rating=None,
                    user_rating_count=0,
                    bayesian_rating=4.1,
                    vibes=["coffee_sweet"],
                    estimated_duration_min=45,
                    open_now=True,
                ),
                Activity(
                    place_id="overlong_open",
                    name="Overlong Open Spot",
                    lat=lat,
                    lng=lng,
                    rating=4.9,
                    user_rating_count=2000,
                    bayesian_rating=4.89,
                    vibes=["games_active"],
                    estimated_duration_min=105,
                    open_now=True,
                ),
                Activity(
                    place_id="fitting_open",
                    name="Perfect Fit Spot",
                    lat=lat,
                    lng=lng,
                    rating=4.5,
                    user_rating_count=500,
                    bayesian_rating=4.48,
                    vibes=["coffee_sweet"],
                    estimated_duration_min=60,
                    open_now=True,
                ),
            ]

        async def geocode(self, query: str) -> list[GeocodeResult]:
            return []

    settings = Settings(google_places_api_key="", boring_button_db_path=str(tmp_path / "strict.db"))
    svc = BoringButtonService(settings=settings, provider=StaticProvider())
    client = TestClient(create_app(settings=settings, service=svc))

    # Strict pass must exclude closed, unknown-hours, unrated, and 105m (>90m) spots
    res = client.post(
        "/api/suggest",
        json={
            "lat": 37.7749,
            "lng": -122.4194,
            "radius_km": 5.0,
            "available_minutes": 90,
            "min_rating": 4.3,
            "open_now_only": True,
        },
    )
    assert res.status_code == 200
    assert res.json()["activity"]["place_id"] == "fitting_open"
    assert res.json()["candidates_considered"] == 1

    # When only closed/unknown-hours spots exist and open_now_only=True, return 404 instead of a closed venue
    class ClosedOnlyProvider(StaticProvider):
        async def search_nearby(self, lat: float, lng: float, radius_km: float, available_minutes: int) -> list[Activity]:
            return [
                Activity(
                    place_id="only_closed",
                    name="Closed Venue",
                    lat=lat,
                    lng=lng,
                    rating=4.9,
                    user_rating_count=500,
                    bayesian_rating=4.85,
                    vibes=["food_drink"],
                    estimated_duration_min=60,
                    open_now=False,
                )
            ]

    settings2 = Settings(google_places_api_key="", boring_button_db_path=str(tmp_path / "strict2.db"))
    svc2 = BoringButtonService(settings=settings2, provider=ClosedOnlyProvider())
    client2 = TestClient(create_app(settings=settings2, service=svc2))
    res2 = client2.post(
        "/api/suggest",
        json={
            "lat": 37.78,
            "lng": -122.42,
            "radius_km": 5.0,
            "available_minutes": 90,
            "open_now_only": True,
        },
    )
    assert res2.status_code == 404


def test_spatial_cache_reuse_and_geocode_caching(tmp_path: Path) -> None:
    from boring_button.models import Activity, GeocodeResult
    from boring_button.service import BoringButtonService

    class CountingProvider:
        def __init__(self) -> None:
            self.search_calls: list[float] = []
            self.geocode_calls: list[str] = []

        async def search_nearby(self, lat: float, lng: float, radius_km: float, available_minutes: int) -> list[Activity]:
            self.search_calls.append(radius_km)
            return [
                Activity(
                    place_id="spatial_1",
                    name="Neighborhood Cafe",
                    lat=lat + 0.005,
                    lng=lng + 0.005,
                    rating=4.7,
                    user_rating_count=400,
                    bayesian_rating=4.65,
                    vibes=["coffee_sweet"],
                    estimated_duration_min=45,
                    open_now=True,
                    opening_periods=[{"open": {"day": 0, "hour": 0, "minute": 0}}],
                    utc_offset_minutes=-480,
                    source="google_places",
                )
            ]

        async def geocode(self, query: str) -> list[GeocodeResult]:
            self.geocode_calls.append(query)
            return [GeocodeResult(name="Austin", address="Austin, TX", lat=30.2672, lng=-97.7431)]

    provider = CountingProvider()
    settings = Settings(
        google_places_api_key="fake-key",
        boring_button_db_path=str(tmp_path / "spatial.db"),
        boring_button_min_fetch_radius_km=10.0,
    )
    svc = BoringButtonService(settings=settings, provider=provider)
    client = TestClient(create_app(settings=settings, service=svc))

    # First call at 5 km should fetch superset 10 km once
    r1 = client.post(
        "/api/suggest",
        json={"lat": 37.7749, "lng": -122.4194, "radius_km": 5.0, "available_minutes": 60, "open_now_only": True},
    )
    assert r1.status_code == 200
    assert provider.search_calls == [10.0]

    # Tweaking radius (3 km, 8 km), time (30m, 180m), or moving ~1.5 km inside the 10 km circle -> 0 new API calls
    for payload in [
        {"lat": 37.7749, "lng": -122.4194, "radius_km": 3.0, "available_minutes": 30, "open_now_only": True},
        {"lat": 37.7749, "lng": -122.4194, "radius_km": 8.0, "available_minutes": 180, "open_now_only": True},
        {"lat": 37.7850, "lng": -122.4150, "radius_km": 5.0, "available_minutes": 90, "open_now_only": True},
    ]:
        r = client.post("/api/suggest", json=payload)
        assert r.status_code == 200
    assert len(provider.search_calls) == 1

    # Expanding radius outside the 10 km circle triggers a new fetch at 20 km
    r_big = client.post(
        "/api/suggest",
        json={"lat": 37.7749, "lng": -122.4194, "radius_km": 20.0, "available_minutes": 120},
    )
    assert r_big.status_code == 200
    assert provider.search_calls == [10.0, 20.0]

    # Geocode caching normalizes whitespace and case
    assert client.get("/api/geocode", params={"q": "Austin"}).status_code == 200
    assert client.get("/api/geocode", params={"q": "  austin  "}).status_code == 200
    assert len(provider.geocode_calls) == 1


def test_demo_mode_handles_nearby_location_moves(tmp_path: Path) -> None:
    client = _make_client(tmp_path)
    # First press at point A
    r1 = client.post(
        "/api/suggest",
        json={"lat": 37.7749, "lng": -122.4194, "radius_km": 5.0, "available_minutes": 90},
    )
    assert r1.status_code == 200

    # Move ~6 km away and search with a tight 2 km radius (must generate venues around new point, not 404)
    r2 = client.post(
        "/api/suggest",
        json={"lat": 37.8289, "lng": -122.4194, "radius_km": 2.0, "available_minutes": 90},
    )
    assert r2.status_code == 200
    assert r2.json()["activity"]["distance_km"] <= 2.0


def test_radius_fallback_consistent_between_first_and_cached_press(tmp_path: Path) -> None:
    from boring_button.models import Activity, GeocodeResult
    from boring_button.service import BoringButtonService

    class FarPlaceProvider:
        def __init__(self) -> None:
            self.calls = 0

        async def search_nearby(self, lat: float, lng: float, radius_km: float, available_minutes: int) -> list[Activity]:
            self.calls += 1
            # Single venue ~5.5 km away (outside req.radius_km=3.0, inside min_fetch_radius_km=10.0)
            return [
                Activity(
                    place_id="far_1",
                    name="Worth The Drive",
                    lat=lat + 0.05,
                    lng=lng,
                    rating=4.8,
                    user_rating_count=800,
                    bayesian_rating=4.77,
                    vibes=["arts_culture"],
                    estimated_duration_min=60,
                    open_now=True,
                    source="google_places",
                )
            ]

        async def geocode(self, query: str) -> list[GeocodeResult]:
            return []

    provider = FarPlaceProvider()
    settings = Settings(
        google_places_api_key="fake-key",
        boring_button_db_path=str(tmp_path / "fallback.db"),
        boring_button_min_fetch_radius_km=10.0,
    )
    svc = BoringButtonService(settings=settings, provider=provider)
    client = TestClient(create_app(settings=settings, service=svc))

    payload = {"lat": 37.7749, "lng": -122.4194, "radius_km": 3.0, "available_minutes": 90}
    r1 = client.post("/api/suggest", json=payload)
    r2 = client.post("/api/suggest", json=payload)
    assert r1.status_code == 200
    assert r2.status_code == 200
    assert r1.json()["activity"]["place_id"] == "far_1"
    assert r2.json()["activity"]["place_id"] == "far_1"
    assert provider.calls == 1


def test_capped_superset_refetches_sparse_subarea_once(tmp_path: Path) -> None:
    from boring_button.models import Activity, GeocodeResult
    from boring_button.service import BoringButtonService

    class CappedProvider:
        def __init__(self) -> None:
            self.calls: list[tuple[float, float, float]] = []

        async def search_nearby(self, lat: float, lng: float, radius_km: float, available_minutes: int) -> list[Activity]:
            self.calls.append((lat, lng, radius_km))
            if radius_km >= 10.0:
                # 20 downtown places clustered at (37.7749, -122.4194), hitting Google's 20-result cap
                return [
                    Activity(
                        place_id=f"dt_{i}",
                        name=f"Downtown Spot {i}",
                        lat=37.7749 + i * 0.0001,
                        lng=-122.4194,
                        rating=4.7,
                        user_rating_count=500,
                        bayesian_rating=4.67,
                        vibes=["coffee_sweet"],
                        estimated_duration_min=45,
                        open_now=True,
                        source="google_places",
                    )
                    for i in range(20)
                ]
            # Tight sub-area search returns local places (<20, uncapped)
            return [
                Activity(
                    place_id="sub_1",
                    name="Local Subarea Cafe",
                    lat=lat,
                    lng=lng,
                    rating=4.8,
                    user_rating_count=300,
                    bayesian_rating=4.75,
                    vibes=["coffee_sweet"],
                    estimated_duration_min=45,
                    open_now=True,
                    source="google_places",
                )
            ]

        async def geocode(self, query: str) -> list[GeocodeResult]:
            return []

    provider = CappedProvider()
    settings = Settings(
        google_places_api_key="fake-key",
        boring_button_db_path=str(tmp_path / "capped.db"),
        boring_button_min_fetch_radius_km=10.0,
    )
    svc = BoringButtonService(settings=settings, provider=provider)
    client = TestClient(create_app(settings=settings, service=svc))

    # First press fetches capped 10 km superset
    r1 = client.post(
        "/api/suggest",
        json={"lat": 37.7749, "lng": -122.4194, "radius_km": 5.0, "available_minutes": 60},
    )
    assert r1.status_code == 200
    assert len(provider.calls) == 1

    # Shifted 5 km away with 2 km radius (inside 10 km circle, but 0 downtown places are within 2 km)
    sub_payload = {"lat": 37.8200, "lng": -122.4194, "radius_km": 2.0, "available_minutes": 60}
    r2 = client.post("/api/suggest", json=sub_payload)
    assert r2.status_code == 200
    assert r2.json()["activity"]["place_id"] == "sub_1"
    assert len(provider.calls) == 2
    assert provider.calls[1][2] == 2.0

    # Repeat press at sub-area hits the uncapped 2 km cache with 0 extra calls
    r3 = client.post("/api/suggest", json=sub_payload)
    assert r3.status_code == 200
    assert len(provider.calls) == 2

    # Empty sub-area returning [] still records uncapped coverage so repeats do not re-hit Google
    class EmptySubareaProvider(CappedProvider):
        async def search_nearby(self, lat: float, lng: float, radius_km: float, available_minutes: int) -> list[Activity]:
            if radius_km < 10.0:
                self.calls.append((lat, lng, radius_km))
                return []
            return await super().search_nearby(lat, lng, radius_km, available_minutes)

    empty_provider = EmptySubareaProvider()
    empty_settings = Settings(
        google_places_api_key="fake-key",
        boring_button_db_path=str(tmp_path / "empty_sub.db"),
        boring_button_min_fetch_radius_km=10.0,
    )
    empty_client = TestClient(create_app(settings=empty_settings, service=BoringButtonService(settings=empty_settings, provider=empty_provider)))
    assert empty_client.post("/api/suggest", json={"lat": 37.7749, "lng": -122.4194, "radius_km": 5.0, "available_minutes": 60}).status_code == 200
    assert empty_client.post("/api/suggest", json=sub_payload).status_code == 200
    assert empty_client.post("/api/suggest", json=sub_payload).status_code == 200
    assert len(empty_provider.calls) == 2
