from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from .config import Settings, get_settings
from .models import (
    AppStatus,
    FeedbackRequest,
    FeedbackResponse,
    GeocodeResult,
    ProfileCreateRequest,
    ProfileStats,
    SuggestRequest,
    SuggestResponse,
)
from .recommender import VIBES
from .service import BoringButtonService, NoCandidatesError

STATIC_DIR = Path(__file__).resolve().parents[2] / "static"


def create_app(
    settings: Settings | None = None,
    service: BoringButtonService | None = None,
) -> FastAPI:
    cfg = settings or get_settings()
    svc = service or BoringButtonService(cfg)

    app = FastAPI(
        title="Boring Button",
        version="0.1.0",
        description="Press one button when you're bored to get a personalized, highly-rated local activity.",
    )
    app.state.service = svc

    @app.get("/api/status", response_model=AppStatus)
    async def api_status() -> AppStatus:
        return AppStatus(
            source_mode=svc.source_mode,
            has_google_places_key=cfg.has_google_places_key,
            default_lat=cfg.boring_button_default_lat,
            default_lng=cfg.boring_button_default_lng,
            vibes=[{"id": vibe, "label": label} for vibe, label in VIBES],
        )

    @app.post("/api/suggest", response_model=SuggestResponse)
    async def api_suggest(req: SuggestRequest) -> SuggestResponse:
        try:
            return await svc.suggest(req)
        except NoCandidatesError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"Failed to fetch suggestions: {exc}") from exc

    @app.post("/api/feedback", response_model=FeedbackResponse)
    async def api_feedback(req: FeedbackRequest) -> FeedbackResponse:
        try:
            return svc.record_feedback(req)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.get("/api/profiles")
    async def api_list_profiles() -> list[dict[str, str]]:
        return svc.list_profiles()

    @app.post("/api/profiles", response_model=ProfileStats)
    async def api_create_profile(req: ProfileCreateRequest) -> ProfileStats:
        return svc.create_profile(req.profile_id, req.name)

    @app.get("/api/profiles/{profile_id}", response_model=ProfileStats)
    async def api_get_profile(profile_id: str) -> ProfileStats:
        return svc.get_profile_stats(profile_id)

    @app.post("/api/profiles/{profile_id}/reset", response_model=ProfileStats)
    async def api_reset_profile(profile_id: str) -> ProfileStats:
        return svc.reset_profile(profile_id)

    @app.get("/api/geocode", response_model=list[GeocodeResult])
    async def api_geocode(q: str = Query(..., min_length=2, max_length=120)) -> list[GeocodeResult]:
        return await svc.geocode(q)

    if STATIC_DIR.exists():
        app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

        @app.get("/", include_in_schema=False)
        async def serve_index() -> FileResponse:
            return FileResponse(STATIC_DIR / "index.html")

    return app


app = create_app()
