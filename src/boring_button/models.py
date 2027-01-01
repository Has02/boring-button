from __future__ import annotations

from enum import Enum
from typing import Any
from pydantic import BaseModel, Field


class FeedbackAction(str, Enum):
    lets_go = "lets_go"
    save = "save"
    skip = "skip"
    not_for_me = "not_for_me"


FEEDBACK_REWARDS: dict[FeedbackAction, float] = {
    FeedbackAction.lets_go: 1.0,
    FeedbackAction.save: 0.35,
    FeedbackAction.skip: -0.15,
    FeedbackAction.not_for_me: -1.0,
}


class Activity(BaseModel):
    place_id: str
    name: str
    address: str = ""
    lat: float
    lng: float
    rating: float | None = None
    user_rating_count: int = 0
    bayesian_rating: float = 4.1
    price_level: int = 0  # 0=free/unspecified, 1=$, 2=$$, 3=$$$, 4=$$$$
    primary_type: str = "point_of_interest"
    primary_type_label: str = "Local Spot"
    types: list[str] = Field(default_factory=list)
    vibes: list[str] = Field(default_factory=list)
    estimated_duration_min: int = 60
    open_now: bool | None = None
    opening_periods: list[dict[str, Any]] | None = None
    utc_offset_minutes: int | None = None
    summary: str | None = None
    google_maps_uri: str | None = None
    website_uri: str | None = None
    source: str = "google_places"
    distance_km: float | None = None


class SuggestRequest(BaseModel):
    profile_id: str = Field(default="default", min_length=1, max_length=64)
    lat: float = Field(..., ge=-90.0, le=90.0)
    lng: float = Field(..., ge=-180.0, le=180.0)
    radius_km: float = Field(default=5.0, ge=0.5, le=50.0)
    available_minutes: int = Field(default=90, ge=15, le=480)
    min_rating: float = Field(default=4.0, ge=0.0, le=5.0)
    open_now_only: bool = False
    adventure: float = Field(default=0.35, ge=0.0, le=1.0)
    exclude_place_ids: list[str] = Field(default_factory=list)


class SuggestResponse(BaseModel):
    activity: Activity
    reasons: list[str]
    match_score: float
    exploration_bonus: float
    source_mode: str
    candidates_considered: int


class FeedbackRequest(BaseModel):
    profile_id: str = Field(default="default", min_length=1, max_length=64)
    place_id: str = Field(..., min_length=1)
    action: FeedbackAction
    available_minutes: int = Field(default=90, ge=15, le=480)
    distance_km: float = Field(default=2.0, ge=0.0, le=100.0)


class FeedbackResponse(BaseModel):
    status: str = "ok"
    profile_id: str
    place_id: str
    action: FeedbackAction
    reward: float
    total_interactions: int


class VibeAffinity(BaseModel):
    vibe: str
    label: str
    score: float


class InteractionRecord(BaseModel):
    place_id: str
    name: str
    primary_type_label: str
    action: FeedbackAction
    reward: float
    created_at: str


class ProfileStats(BaseModel):
    profile_id: str
    name: str
    total_interactions: int
    top_vibes: list[VibeAffinity]
    recent_history: list[InteractionRecord]


class ProfileCreateRequest(BaseModel):
    profile_id: str = Field(..., min_length=1, max_length=64, pattern=r"^[a-zA-Z0-9_-]+$")
    name: str = Field(..., min_length=1, max_length=80)


class GeocodeResult(BaseModel):
    name: str
    address: str
    lat: float
    lng: float


class AppStatus(BaseModel):
    source_mode: str
    has_google_places_key: bool
    default_lat: float
    default_lng: float
    vibes: list[dict[str, Any]]
