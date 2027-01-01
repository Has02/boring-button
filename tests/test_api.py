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
