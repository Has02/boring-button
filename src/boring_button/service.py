from __future__ import annotations

from typing import Protocol

from .config import Settings
from .db import Database
from .models import (
    FEEDBACK_REWARDS,
    Activity,
    FeedbackRequest,
    FeedbackResponse,
    GeocodeResult,
    ProfileStats,
    SuggestRequest,
    SuggestResponse,
)
from .places import DemoPlacesClient, GooglePlacesClient, duration_bucket, haversine_km
from .recommender import ThompsonRecommender, extract_features


class PlacesProvider(Protocol):
    async def search_nearby(
        self,
        lat: float,
        lng: float,
        radius_km: float,
        available_minutes: int,
    ) -> list[Activity]: ...

    async def geocode(self, query: str) -> list[GeocodeResult]: ...


class NoCandidatesError(Exception):
    """Raised when no activities match the user's filters."""


class BoringButtonService:
    def __init__(
        self,
        settings: Settings,
        db: Database | None = None,
        provider: PlacesProvider | None = None,
        recommender: ThompsonRecommender | None = None,
    ) -> None:
        self.settings = settings
        self.db = db or Database(settings.resolved_db_path)
        self.recommender = recommender or ThompsonRecommender()

        if provider is not None:
            self.provider = provider
            self.source_mode = "google_places" if settings.has_google_places_key else "demo"
        elif settings.has_google_places_key:
            self.provider = GooglePlacesClient(settings.google_places_api_key)
            self.source_mode = "google_places"
        else:
            self.provider = DemoPlacesClient()
            self.source_mode = "demo"

    def _cache_key(self, lat: float, lng: float, radius_km: float, available_minutes: int) -> str:
        return (
            f"v2:{self.source_mode}:"
            f"{round(lat, 3)}:{round(lng, 3)}:"
            f"{round(radius_km, 1)}:{duration_bucket(available_minutes)}"
        )

    async def _fetch_candidates(self, req: SuggestRequest) -> list[Activity]:
        open_now_ttl_seconds = 900.0  # 15 minutes for live open_now accuracy
        key = self._cache_key(req.lat, req.lng, req.radius_km, req.available_minutes)
        ttl_hours = (
            min(float(self.settings.boring_button_cache_ttl_hours), open_now_ttl_seconds / 3600.0)
            if req.open_now_only
            else float(self.settings.boring_button_cache_ttl_hours)
        )
        cached = self.db.get_cached_search_with_age(key, ttl_hours=ttl_hours)
        cache_age_seconds = 0.0
        if cached is not None and len(cached[0]) > 0:
            activities, cache_age_seconds = cached
        else:
            activities = await self.provider.search_nearby(
                lat=req.lat,
                lng=req.lng,
                radius_km=req.radius_km,
                available_minutes=req.available_minutes,
            )
            if activities:
                self.db.save_search_cache(key, activities)

        # Recompute exact distances and drop stale open_now flags older than 15 min
        stale_open_status = cache_age_seconds > open_now_ttl_seconds
        enriched: list[Activity] = []
        for act in activities:
            dist = round(haversine_km(req.lat, req.lng, act.lat, act.lng), 2)
            updates: dict[str, object] = {"distance_km": dist}
            if stale_open_status:
                updates["open_now"] = None
            enriched.append(act.model_copy(update=updates))
        return enriched

    async def suggest(self, req: SuggestRequest) -> SuggestResponse:
        _, state = self.db.ensure_profile(req.profile_id)
        candidates = await self._fetch_candidates(req)
        if not candidates:
            raise NoCandidatesError("No places were found near this location. Try increasing your radius.")

        excluded = set(req.exclude_place_ids)

        def _filter(
            pool: list[Activity],
            *,
            enforce_radius: bool = True,
            enforce_rating: bool = True,
            enforce_time: bool = True,
            enforce_exclude: bool = True,
        ) -> list[Activity]:
            out: list[Activity] = []
            for act in pool:
                if enforce_exclude and act.place_id in excluded:
                    continue
                if enforce_radius and act.distance_km is not None and act.distance_km > req.radius_km:
                    continue
                if req.open_now_only and act.open_now is not True:
                    continue
                if enforce_rating and req.min_rating > 0 and (act.rating is None or act.rating < req.min_rating):
                    continue
                if enforce_time and act.estimated_duration_min > req.available_minutes:
                    continue
                out.append(act)
            return out

        # Progressive relaxation while always honoring open_now_only when requested
        filtered = _filter(candidates)
        if not filtered:
            filtered = _filter(candidates, enforce_rating=False)
        if not filtered:
            filtered = _filter(candidates, enforce_time=False)
        if not filtered:
            filtered = _filter(candidates, enforce_time=False, enforce_rating=False)
        if not filtered:
            filtered = _filter(candidates, enforce_time=False, enforce_rating=False, enforce_exclude=False)
        if not filtered:
            filtered = _filter(
                candidates,
                enforce_radius=False,
                enforce_time=False,
                enforce_rating=False,
                enforce_exclude=False,
            )
        if not filtered:
            if req.open_now_only:
                raise NoCandidatesError("No open places matched your filters right now.")
            raise NoCandidatesError("No activities matched your filters. Try expanding the search radius.")

        penalties = self.db.get_recent_penalties(req.profile_id)
        ranked = self.recommender.rank_candidates(
            state=state,
            candidates=filtered,
            available_minutes=req.available_minutes,
            adventure=req.adventure,
            recent_penalties=penalties,
        )
        top = ranked[0]
        return SuggestResponse(
            activity=top.activity,
            reasons=top.reasons,
            match_score=round(top.total_score, 3),
            exploration_bonus=round(top.exploration_bonus, 3),
            source_mode=self.source_mode,
            candidates_considered=len(filtered),
        )

    def record_feedback(self, req: FeedbackRequest) -> FeedbackResponse:
        _, state = self.db.ensure_profile(req.profile_id)
        activity = self.db.get_activity(req.place_id)
        if activity is None:
            raise KeyError(f"Unknown place_id: {req.place_id}")

        reward = FEEDBACK_REWARDS[req.action]
        features = extract_features(activity, req.available_minutes, req.distance_km)
        state.update(features, reward)

        self.db.save_bandit_state(req.profile_id, state)
        self.db.record_interaction(
            profile_id=req.profile_id,
            place_id=req.place_id,
            action=req.action,
            reward=reward,
            available_minutes=req.available_minutes,
            distance_km=req.distance_km,
        )
        return FeedbackResponse(
            profile_id=req.profile_id,
            place_id=req.place_id,
            action=req.action,
            reward=reward,
            total_interactions=state.n_updates,
        )

    def get_profile_stats(self, profile_id: str) -> ProfileStats:
        name, state = self.db.ensure_profile(profile_id)
        history = self.db.get_recent_history(profile_id)
        return ProfileStats(
            profile_id=profile_id,
            name=name,
            total_interactions=state.n_updates,
            top_vibes=state.top_vibe_affinities(limit=6),
            recent_history=history,
        )

    def list_profiles(self) -> list[dict[str, str]]:
        return self.db.list_profiles()

    def create_profile(self, profile_id: str, name: str) -> ProfileStats:
        self.db.ensure_profile(profile_id, name=name)
        return self.get_profile_stats(profile_id)

    def reset_profile(self, profile_id: str) -> ProfileStats:
        self.db.ensure_profile(profile_id)
        self.db.reset_profile(profile_id)
        return self.get_profile_stats(profile_id)

    async def geocode(self, query: str) -> list[GeocodeResult]:
        return await self.provider.geocode(query)
