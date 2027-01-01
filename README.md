# Boring Button

Press one button when you're bored to get a personalized, highly-rated local activity that fits your radius and available time.

## Features (Phase 1)

- **Google Places API (New) integration** (`places:searchNearby` + Nominatim-first geocoding) with cost-optimized **Enterprise-only field mask** (no Atmosphere SKU fields), **single-call** unified category search, **spatial SQLite cache reuse** (superset radius with 7-day TTL), **local `regularOpeningHours` open-now evaluation**, Bayesian-smoothed ratings, and cached geocoding.
- **Zero-key Demo Mode** when `GOOGLE_PLACES_API_KEY` is not set, so you can run and test the full UI and recommender immediately.
- **Thompson Sampling Contextual Bandit recommender** (`src/boring_button/recommender.py`): learns your personal vibe/price/duration/distance preferences from quick feedback (`Let's Go`, `Save Idea`, `Try Another`, `Not My Vibe`), balances exploration vs. exploitation via the **Surprise factor** slider, and explains *why* each spot was picked.
- **Phase 2 ready**: per-user posteriors are stored in SQLite (`profiles` table) and `ThompsonRecommender.rank_joint_candidates()` already implements Nash social welfare joint scoring for future 2-profile matching.

## Quickstart

```bash
pip install -e ".[dev]"
cp .env.example .env
# Add your Google Places API (New) key to .env (optional — runs in Demo Mode without one)
uvicorn boring_button.app:app --reload --port 8000
```

Then open [http://localhost:8000](http://localhost:8000).

## Running Tests

```bash
pytest
```

## API Endpoints

- `GET /api/status` — current data source mode (`google_places` or `demo`) and defaults
- `POST /api/suggest` — press the button (`lat`, `lng`, `radius_km`, `available_minutes`, `min_rating`, `open_now_only`, `adventure`)
- `POST /api/feedback` — record feedback (`lets_go`, `save`, `skip`, `not_for_me`) and update the bandit posterior
- `GET /api/profiles` / `POST /api/profiles` / `GET /api/profiles/{id}` / `POST /api/profiles/{id}/reset`
- `GET /api/geocode?q=...` — resolve a city or address to coordinates
