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
from .places import DemoPlacesClient, GooglePlacesClient, evaluate_open_now, haversine_km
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
            self.provider = GooglePlacesClient(
                settings.google_places_api_key,
                nominatim_first=settings.boring_button_nominatim_first,
            )
            self.source_mode = "google_places"
        else:
            self.provider = DemoPlacesClient()
            self.source_mode = "demo"

    async def _fetch_candidates(self, req: SuggestRequest) -> list[Activity]:
        ttl_hours = float(self.settings.boring_button_cache_ttl_hours)
        open_now_fallback_ttl_seconds = 900.0
        query_radius_km = min(50.0, max(req.radius_km, self.settings.boring_button_min_fetch_radius_km))

        # Demo Mode is free and synthesizes venues around the requested coordinates, so skip spatial cache reuse
        if self.source_mode == "demo":
            fresh = await self.provider.search_nearby(
                lat=req.lat,
                lng=req.lng,
                radius_km=query_radius_km,
                available_minutes=req.available_minutes,
            )
            if fresh:
                self.db.upsert_activities(fresh)
            return [
                act.model_copy(update={"distance_km": round(haversine_km(req.lat, req.lng, act.lat, act.lng), 2)})
                for act in fresh
            ]

        # Spatial cache check: reuse SQLite activities if a fresh superset circle covers this request
        covered, capped_only = self.db.area_coverage(
            source=self.source_mode,
            lat=req.lat,
            lng=req.lng,
            radius_km=req.radius_km,
            ttl_hours=ttl_hours,
        )
        cached_with_age: list[tuple[Activity, float]] = []
        if covered:
            # Query using the same superset radius as a fresh fetch so suggest()'s radius fallback behaves identically
            cached_with_age = self.db.get_nearby_activities(
                source=self.source_mode,
                lat=req.lat,
                lng=req.lng,
                radius_km=query_radius_km,
                ttl_hours=ttl_hours,
            )

        in_radius_count = sum(1 for act, _ in cached_with_age if (act.distance_km or 0.0) <= req.radius_km)
        needs_subarea_refetch = covered and capped_only and in_radius_count < 5

        if not covered or needs_subarea_refetch:
            # Use exact req.radius_km when refilling a sparse sub-area of a capped 20-result superset
            fetch_radius_km = req.radius_km if needs_subarea_refetch else query_radius_km
            fresh = await self.provider.search_nearby(
                lat=req.lat,
                lng=req.lng,
                radius_km=fetch_radius_km,
                available_minutes=req.available_minutes,
            )
            if fresh:
                self.db.upsert_activities(fresh)
                self.db.record_fetched_area(
                    self.source_mode,
                    req.lat,
                    req.lng,
                    fetch_radius_km,
                    is_capped=len(fresh) >= 20,
                )
            if needs_subarea_refetch:
                cached_with_age = self.db.get_nearby_activities(
                    source=self.source_mode,
                    lat=req.lat,
                    lng=req.lng,
                    radius_km=query_radius_km,
                    ttl_hours=ttl_hours,
                )
            else:
                cached_with_age = [(act, 0.0) for act in fresh]

        # Recompute exact distances and evaluate open_now locally from regularOpeningHours
        enriched: list[Activity] = []
        for act, age_seconds in cached_with_age:
            dist = round(haversine_km(req.lat, req.lng, act.lat, act.lng), 2)
            updates: dict[str, object] = {"distance_km": dist}
            if act.opening_periods is not None and act.utc_offset_minutes is not None:
                updates["open_now"] = evaluate_open_now(act.opening_periods, act.utc_offset_minutes)
            elif age_seconds > open_now_fallback_ttl_seconds and act.source != "demo":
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
        cached = self.db.get_cached_geocode(query)
        if cached is not None:
            return cached
        results = await self.provider.geocode(query)
        if results:
            self.db.save_geocode_cache(query, results)
        return results
