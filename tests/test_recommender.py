from __future__ import annotations

import numpy as np

from boring_button.models import Activity
from boring_button.recommender import (
    BanditState,
    ThompsonRecommender,
    compute_time_fit,
    extract_features,
)


def _make_activity(
    place_id: str,
    name: str,
    vibes: list[str],
    rating: float = 4.6,
    reviews: int = 400,
    duration: int = 60,
    price: int = 1,
    distance_km: float = 1.5,
) -> Activity:
    return Activity(
        place_id=place_id,
        name=name,
        lat=37.77,
        lng=-122.41,
        rating=rating,
        user_rating_count=reviews,
        bayesian_rating=rating,
        price_level=price,
        primary_type="test",
        primary_type_label="Test",
        vibes=vibes,
        estimated_duration_min=duration,
        distance_km=distance_km,
    )


def test_time_fit_prefers_activities_within_window() -> None:
    assert compute_time_fit(60, 90) == 1.0
    assert compute_time_fit(180, 60) < 0.1
    assert compute_time_fit(20, 120) < compute_time_fit(90, 120)


def test_bandit_learns_user_vibe_preferences() -> None:
    state = BanditState.fresh()
    rec = ThompsonRecommender()

    museum = _make_activity("m1", "Art Museum", ["arts_culture", "creative_learning"], duration=90)
    bar = _make_activity("b1", "Loud Bar", ["nightlife_music", "social_hangout"], duration=90)

    # User repeatedly loves museums and dislikes bars
    for _ in range(5):
        state.update(extract_features(museum, 90, 1.5), reward=1.0)
        state.update(extract_features(bar, 90, 1.5), reward=-1.0)

    rng = np.random.default_rng(42)
    ranked = rec.rank_candidates(state, [bar, museum], available_minutes=90, adventure=0.1, rng=rng)
    assert ranked[0].activity.place_id == "m1"
    assert state.n_updates == 10

    top_vibes = {v.vibe: v.score for v in state.top_vibe_affinities(limit=12)}
    assert top_vibes["arts_culture"] > top_vibes["nightlife_music"]


def test_bandit_state_json_roundtrip() -> None:
    state = BanditState.fresh()
    act = _make_activity("c1", "Cafe", ["coffee_sweet"])
    state.update(extract_features(act, 60, 1.0), reward=1.0)

    restored = BanditState.from_json(state.to_json())
    assert restored.n_updates == 1
    assert np.allclose(restored.A, state.A)
    assert np.allclose(restored.b, state.b)


def test_joint_two_profile_scoring_finds_compromise() -> None:
    """Verify Phase-2-ready joint scorer picks an activity both profiles enjoy."""
    state_a = BanditState.fresh()
    state_b = BanditState.fresh()
    rec = ThompsonRecommender()

    hike = _make_activity("hike", "Steep Hike", ["outdoors_nature", "games_active"], duration=90)
    museum = _make_activity("museum", "Quiet Museum", ["arts_culture", "creative_learning"], duration=90)
    botanical = _make_activity("garden", "Botanical Garden", ["outdoors_nature", "arts_culture"], duration=90)

    # Profile A loves outdoors, dislikes museums
    for _ in range(6):
        state_a.update(extract_features(hike, 90, 1.5), reward=1.0)
        state_a.update(extract_features(museum, 90, 1.5), reward=-1.0)

    # Profile B loves arts/culture, dislikes intense hikes
    for _ in range(6):
        state_b.update(extract_features(museum, 90, 1.5), reward=1.0)
        state_b.update(extract_features(hike, 90, 1.5), reward=-1.0)

    rng = np.random.default_rng(7)
    ranked = rec.rank_joint_candidates(
        state_a, state_b, [hike, museum, botanical], available_minutes=90, adventure=0.05, rng=rng
    )
    assert ranked[0].activity.place_id == "garden"
