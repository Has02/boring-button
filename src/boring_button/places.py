from __future__ import annotations

import hashlib
import math
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx

from .models import Activity, GeocodeResult

GOOGLE_NEARBY_URL = "https://places.googleapis.com/v1/places:searchNearby"
GOOGLE_TEXT_SEARCH_URL = "https://places.googleapis.com/v1/places:searchText"

# Enterprise SKU field mask (~$35/1k, avoids Enterprise + Atmosphere ~$40/1k by omitting editorialSummary)
GOOGLE_FIELD_MASK = ",".join(
    [
        "places.id",
        "places.displayName",
        "places.formattedAddress",
        "places.location",
        "places.rating",
        "places.userRatingCount",
        "places.priceLevel",
        "places.primaryType",
        "places.primaryTypeDisplayName",
        "places.types",
        "places.regularOpeningHours",
        "places.utcOffsetMinutes",
        "places.googleMapsUri",
        "places.websiteUri",
    ]
)

PRICE_LEVEL_MAP: dict[str, int] = {
    "PRICE_LEVEL_FREE": 0,
    "PRICE_LEVEL_INEXPENSIVE": 1,
    "PRICE_LEVEL_MODERATE": 2,
    "PRICE_LEVEL_EXPENSIVE": 3,
    "PRICE_LEVEL_VERY_EXPENSIVE": 4,
}

# Google Places Table A type -> (canonical vibes, typical duration minutes, display label)
TYPE_METADATA: dict[str, tuple[list[str], int, str]] = {
    # Coffee & quick treats (30-60 min)
    "cafe": (["coffee_sweet", "social_hangout"], 45, "Cafe"),
    "coffee_shop": (["coffee_sweet", "wellness_chill"], 40, "Coffee Shop"),
    "bakery": (["coffee_sweet", "food_drink"], 30, "Bakery"),
    "ice_cream_shop": (["coffee_sweet"], 25, "Ice Cream Shop"),
    "dessert_shop": (["coffee_sweet"], 30, "Dessert Shop"),
    "tea_house": (["coffee_sweet", "wellness_chill"], 50, "Tea House"),
    # Food & dining (60-110 min)
    "restaurant": (["food_drink", "social_hangout"], 85, "Restaurant"),
    "brunch_restaurant": (["food_drink", "social_hangout"], 75, "Brunch Spot"),
    "ramen_restaurant": (["food_drink"], 55, "Ramen Shop"),
    "sushi_restaurant": (["food_drink", "social_hangout"], 85, "Sushi Restaurant"),
    "wine_bar": (["nightlife_music", "food_drink", "social_hangout"], 90, "Wine Bar"),
    "bar": (["nightlife_music", "social_hangout"], 95, "Bar"),
    "pub": (["nightlife_music", "social_hangout"], 90, "Pub"),
    "night_club": (["nightlife_music"], 150, "Night Club"),
    # Outdoors & nature
    "park": (["outdoors_nature", "wellness_chill"], 60, "Park"),
    "botanical_garden": (["outdoors_nature", "arts_culture"], 95, "Botanical Garden"),
    "hiking_area": (["outdoors_nature", "games_active"], 165, "Hiking Trail"),
    "national_park": (["outdoors_nature", "landmarks_explore"], 240, "National Park"),
    "beach": (["outdoors_nature", "wellness_chill"], 140, "Beach"),
    "zoo": (["outdoors_nature", "landmarks_explore"], 180, "Zoo"),
    "aquarium": (["outdoors_nature", "creative_learning"], 135, "Aquarium"),
    # Arts, culture & learning
    "museum": (["arts_culture", "creative_learning"], 120, "Museum"),
    "art_gallery": (["arts_culture", "creative_learning"], 65, "Art Gallery"),
    "cultural_center": (["arts_culture", "creative_learning"], 90, "Cultural Center"),
    "library": (["creative_learning", "wellness_chill"], 60, "Library"),
    "historical_landmark": (["landmarks_explore", "arts_culture"], 60, "Historical Landmark"),
    "tourist_attraction": (["landmarks_explore"], 80, "Local Attraction"),
    "observation_deck": (["landmarks_explore"], 55, "Observation Deck"),
    # Games, active & entertainment
    "bowling_alley": (["games_active", "social_hangout"], 105, "Bowling Alley"),
    "video_arcade": (["games_active", "social_hangout"], 75, "Arcade"),
    "miniature_golf_course": (["games_active", "social_hangout"], 75, "Mini Golf"),
    "climbing_gym": (["games_active"], 110, "Climbing Gym"),
    "escape_room": (["games_active", "social_hangout"], 90, "Escape Room"),
    "movie_theater": (["entertainment_show"], 145, "Movie Theater"),
    "performing_arts_theater": (["entertainment_show", "arts_culture"], 150, "Theater"),
    "concert_hall": (["entertainment_show", "nightlife_music"], 160, "Concert Hall"),
    "comedy_club": (["entertainment_show", "nightlife_music", "social_hangout"], 115, "Comedy Club"),
    "amusement_park": (["games_active", "entertainment_show"], 240, "Amusement Park"),
    # Browsing & wellness
    "book_store": (["shopping_browse", "creative_learning"], 45, "Bookstore"),
    "record_store": (["shopping_browse", "nightlife_music"], 45, "Record Store"),
    "market": (["shopping_browse", "food_drink"], 60, "Local Market"),
    "spa": (["wellness_chill"], 120, "Spa"),
}

# Unified Table A type list (<=50 types) so one searchNearby call covers all time windows and vibes
UNIFIED_ACTIVITY_TYPES: list[str] = [
    "coffee_shop",
    "cafe",
    "bakery",
    "ice_cream_shop",
    "tea_house",
    "park",
    "botanical_garden",
    "hiking_area",
    "museum",
    "art_gallery",
    "cultural_center",
    "historical_landmark",
    "tourist_attraction",
    "book_store",
    "market",
    "bowling_alley",
    "video_arcade",
    "comedy_club",
    "movie_theater",
    "performing_arts_theater",
    "concert_hall",
    "zoo",
    "aquarium",
    "spa",
    "restaurant",
    "wine_bar",
    "bar",
]


def evaluate_open_now(
    opening_periods: list[dict[str, Any]] | None,
    utc_offset_minutes: int | None,
    now_utc: datetime | None = None,
) -> bool | None:
    """Evaluate whether a venue is open right now from Google regularOpeningHours.periods."""
    if not opening_periods or utc_offset_minutes is None:
        return None

    now = now_utc or datetime.now(timezone.utc)
    local_dt = now + timedelta(minutes=utc_offset_minutes)
    # Google day: 0=Sunday .. 6=Saturday; Python weekday(): 0=Monday .. 6=Sunday
    google_day = (local_dt.weekday() + 1) % 7
    now_min = google_day * 1440 + local_dt.hour * 60 + local_dt.minute

    for period in opening_periods:
        open_info = period.get("open")
        if not isinstance(open_info, dict):
            continue
        close_info = period.get("close")
        if close_info is None:
            # Google represents 24/7 venues with an open period and no close key
            return True
        if not isinstance(close_info, dict):
            continue

        open_min = int(open_info.get("day", 0)) * 1440 + int(open_info.get("hour", 0)) * 60 + int(open_info.get("minute", 0))
        close_min = int(close_info.get("day", 0)) * 1440 + int(close_info.get("hour", 0)) * 60 + int(close_info.get("minute", 0))

        if open_min <= close_min:
            if open_min <= now_min < close_min:
                return True
        else:
            # Wraps across Saturday night -> Sunday morning
            if now_min >= open_min or now_min < close_min:
                return True

    return False


def haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    earth_radius_km = 6371.0
    dlat = math.radians(lat2 - lat1)
    dlng = math.radians(lng2 - lng1)
    a = (
        math.sin(dlat / 2) ** 2
        + math.cos(math.radians(lat1)) * math.cos(math.radians(lat2)) * math.sin(dlng / 2) ** 2
    )
    return 2 * earth_radius_km * math.asin(min(1.0, math.sqrt(a)))


def compute_bayesian_rating(
    rating: float | None,
    user_rating_count: int,
    prior_mean: float = 4.1,
    prior_weight: int = 30,
) -> float:
    if rating is None:
        return prior_mean
    v = max(0, user_rating_count)
    return round((v / (v + prior_weight)) * rating + (prior_weight / (v + prior_weight)) * prior_mean, 3)


def infer_vibes_and_duration(primary_type: str, types: list[str]) -> tuple[list[str], int, str]:
    vibes: list[str] = []
    duration: int | None = None
    label: str | None = None

    ordered_types = [primary_type, *[t for t in types if t != primary_type]]
    for place_type in ordered_types:
        meta = TYPE_METADATA.get(place_type)
        if meta:
            t_vibes, t_dur, t_label = meta
            for vibe in t_vibes:
                if vibe not in vibes:
                    vibes.append(vibe)
            if duration is None:
                duration = t_dur
            if label is None:
                label = t_label

    if not vibes:
        vibes = ["landmarks_explore"]
    if duration is None:
        duration = 75
    if label is None:
        label = primary_type.replace("_", " ").title() if primary_type else "Local Spot"
    return vibes, duration, label


def parse_google_place(raw: dict[str, Any], origin_lat: float, origin_lng: float) -> Activity | None:
    place_id = raw.get("id")
    loc = raw.get("location") or {}
    lat = loc.get("latitude")
    lng = loc.get("longitude")
    if not place_id or lat is None or lng is None:
        return None

    display_name = (raw.get("displayName") or {}).get("text") or "Unnamed Spot"
    primary_type = raw.get("primaryType") or "point_of_interest"
    types = list(raw.get("types") or [])
    vibes, duration, fallback_label = infer_vibes_and_duration(primary_type, types)
    primary_label = (raw.get("primaryTypeDisplayName") or {}).get("text") or fallback_label

    rating = raw.get("rating")
    rating_float = float(rating) if rating is not None else None
    review_count = int(raw.get("userRatingCount") or 0)
    bayes = compute_bayesian_rating(rating_float, review_count)

    price_str = raw.get("priceLevel") or ""
    price_level = PRICE_LEVEL_MAP.get(price_str, 0)

    regular_opening = raw.get("regularOpeningHours") or {}
    current_opening = raw.get("currentOpeningHours") or {}
    opening_periods = regular_opening.get("periods") if isinstance(regular_opening, dict) else None
    utc_offset_raw = raw.get("utcOffsetMinutes")
    utc_offset_minutes = int(utc_offset_raw) if utc_offset_raw is not None else None

    open_now = evaluate_open_now(opening_periods, utc_offset_minutes)
    if open_now is None:
        if isinstance(regular_opening, dict) and "openNow" in regular_opening:
            open_now = regular_opening.get("openNow")
        elif isinstance(current_opening, dict) and "openNow" in current_opening:
            open_now = current_opening.get("openNow")

    summary = (raw.get("editorialSummary") or {}).get("text")
    dist_km = round(haversine_km(origin_lat, origin_lng, float(lat), float(lng)), 2)

    return Activity(
        place_id=place_id,
        name=display_name,
        address=raw.get("formattedAddress") or "",
        lat=float(lat),
        lng=float(lng),
        rating=rating_float,
        user_rating_count=review_count,
        bayesian_rating=bayes,
        price_level=price_level,
        primary_type=primary_type,
        primary_type_label=primary_label,
        types=types,
        vibes=vibes,
        estimated_duration_min=duration,
        open_now=open_now,
        opening_periods=opening_periods,
        utc_offset_minutes=utc_offset_minutes,
        summary=summary,
        google_maps_uri=raw.get("googleMapsUri"),
        website_uri=raw.get("websiteUri"),
        source="google_places",
        distance_km=dist_km,
    )


def duration_bucket(available_minutes: int) -> str:
    if available_minutes <= 50:
        return "quick"
    if available_minutes <= 150:
        return "medium"
    return "long"


async def nominatim_geocode(query: str, timeout: float = 6.0) -> list[GeocodeResult]:
    """Free OpenStreetMap Nominatim geocoding to avoid paid Google Text Search calls."""
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            resp = await client.get(
                "https://nominatim.openstreetmap.org/search",
                params={"q": query, "format": "json", "limit": 5},
                headers={"User-Agent": "boring-button/0.1"},
            )
            if resp.status_code == 200:
                data = resp.json()
                return [
                    GeocodeResult(
                        name=(row.get("display_name") or query).split(",")[0],
                        address=row.get("display_name") or "",
                        lat=float(row["lat"]),
                        lng=float(row["lon"]),
                    )
                    for row in data
                    if "lat" in row and "lon" in row
                ]
    except Exception:
        pass
    return []


class GooglePlacesClient:
    def __init__(self, api_key: str, timeout: float = 12.0, nominatim_first: bool = True) -> None:
        self.api_key = api_key
        self.timeout = timeout
        self.nominatim_first = nominatim_first

    async def search_nearby(
        self,
        lat: float,
        lng: float,
        radius_km: float,
        available_minutes: int,
    ) -> list[Activity]:
        # Single unified searchNearby call (vs. 2-3 parallel batches) cuts per-miss API cost by 50-67%
        radius_meters = float(min(max(radius_km * 1000.0, 500.0), 50000.0))

        headers = {
            "Content-Type": "application/json",
            "X-Goog-Api-Key": self.api_key,
            "X-Goog-FieldMask": GOOGLE_FIELD_MASK,
        }
        body = {
            "includedTypes": UNIFIED_ACTIVITY_TYPES,
            "maxResultCount": 20,
            "rankPreference": "POPULARITY",
            "locationRestriction": {
                "circle": {
                    "center": {"latitude": lat, "longitude": lng},
                    "radius": radius_meters,
                }
            },
        }

        async with httpx.AsyncClient(timeout=self.timeout) as client:
            resp = await client.post(GOOGLE_NEARBY_URL, headers=headers, json=body)
            resp.raise_for_status()
            raw_places = resp.json().get("places") or []

        deduped: dict[str, Activity] = {}
        for raw_place in raw_places:
            parsed = parse_google_place(raw_place, lat, lng)
            if parsed and parsed.place_id not in deduped:
                deduped[parsed.place_id] = parsed
        return list(deduped.values())

    async def geocode(self, query: str) -> list[GeocodeResult]:
        if self.nominatim_first:
            osm_results = await nominatim_geocode(query)
            if osm_results:
                return osm_results

        headers = {
            "Content-Type": "application/json",
            "X-Goog-Api-Key": self.api_key,
            "X-Goog-FieldMask": "places.displayName,places.formattedAddress,places.location",
        }
        body = {"textQuery": query, "maxResultCount": 5}
        async with httpx.AsyncClient(timeout=self.timeout) as client:
            resp = await client.post(GOOGLE_TEXT_SEARCH_URL, headers=headers, json=body)
            resp.raise_for_status()
            places = resp.json().get("places") or []

        out: list[GeocodeResult] = []
        for item in places:
            loc = item.get("location") or {}
            if "latitude" not in loc or "longitude" not in loc:
                continue
            out.append(
                GeocodeResult(
                    name=(item.get("displayName") or {}).get("text") or query,
                    address=item.get("formattedAddress") or "",
                    lat=float(loc["latitude"]),
                    lng=float(loc["longitude"]),
                )
            )
        return out


# Curated local demo catalog anchored dynamically around the user's requested (lat, lng)
_DEMO_TEMPLATES: list[dict[str, Any]] = [
    {
        "slug": "roastery",
        "name": "Sunbeam Coffee Roasters",
        "primary_type": "coffee_shop",
        "rating": 4.8,
        "reviews": 840,
        "price_level": 1,
        "dlat": 0.005,
        "dlng": -0.004,
        "summary": "Small-batch pour-overs, warm cardamom buns, and sunlit corner seats.",
    },
    {
        "slug": "bookshop",
        "name": "Paperback & Pine Books",
        "primary_type": "book_store",
        "rating": 4.9,
        "reviews": 510,
        "price_level": 1,
        "dlat": -0.006,
        "dlng": 0.007,
        "summary": "Independent bookstore with handwritten staff picks and rare design magazines.",
    },
    {
        "slug": "gelato",
        "name": "Veloce Gelateria",
        "primary_type": "ice_cream_shop",
        "rating": 4.7,
        "reviews": 1120,
        "price_level": 1,
        "dlat": 0.008,
        "dlng": 0.003,
        "summary": "Rotating seasonal pistachio, roasted fig, and dark chocolate sorbetto.",
    },
    {
        "slug": "gallery",
        "name": "Foundry Contemporary Gallery",
        "primary_type": "art_gallery",
        "rating": 4.6,
        "reviews": 290,
        "price_level": 0,
        "dlat": -0.011,
        "dlng": -0.008,
        "summary": "Free rotating exhibitions from emerging photographers and sculptors.",
    },
    {
        "slug": "park",
        "name": "Overlook Terrace Park",
        "primary_type": "park",
        "rating": 4.8,
        "reviews": 2340,
        "price_level": 0,
        "dlat": 0.014,
        "dlng": -0.012,
        "summary": "Shaded walking loops, skyline benches, and a quiet afternoon breeze.",
    },
    {
        "slug": "ramen",
        "name": "Kuro Broth Ramen Bar",
        "primary_type": "ramen_restaurant",
        "rating": 4.7,
        "reviews": 1650,
        "price_level": 2,
        "dlat": 0.009,
        "dlng": 0.011,
        "summary": "Rich 18-hour tonkotsu and house-made noodles served at a lively counter.",
    },
    {
        "slug": "botanical",
        "name": "Conservatory Botanical Gardens",
        "primary_type": "botanical_garden",
        "rating": 4.9,
        "reviews": 3890,
        "price_level": 1,
        "dlat": -0.019,
        "dlng": 0.014,
        "summary": "Glasshouse orchids, fern canyons, and peaceful winding paths.",
    },
    {
        "slug": "arcade",
        "name": "Quarterback Retro Arcade",
        "primary_type": "video_arcade",
        "rating": 4.6,
        "reviews": 730,
        "price_level": 1,
        "dlat": 0.013,
        "dlng": 0.016,
        "summary": "Classic 80s cabinets, pinball rows, and craft sodas.",
    },
    {
        "slug": "museum",
        "name": "Museum of Curious Design",
        "primary_type": "museum",
        "rating": 4.8,
        "reviews": 4120,
        "price_level": 2,
        "dlat": -0.016,
        "dlng": -0.019,
        "summary": "Interactive industrial design exhibits and kinetic installations.",
    },
    {
        "slug": "bowling",
        "name": "Midtown Lanes & Lounge",
        "primary_type": "bowling_alley",
        "rating": 4.5,
        "reviews": 920,
        "price_level": 2,
        "dlat": 0.022,
        "dlng": -0.015,
        "summary": "Boutique wooden lanes with great playlists and shareable flatbreads.",
    },
    {
        "slug": "comedy",
        "name": "Cellar Door Comedy Club",
        "primary_type": "comedy_club",
        "rating": 4.7,
        "reviews": 1340,
        "price_level": 2,
        "dlat": -0.010,
        "dlng": 0.021,
        "summary": "Intimate brick-wall room featuring touring headliners and surprise drop-ins.",
    },
    {
        "slug": "wine",
        "name": "Velvet Hour Wine Bar",
        "primary_type": "wine_bar",
        "rating": 4.8,
        "reviews": 620,
        "price_level": 3,
        "dlat": 0.004,
        "dlng": 0.013,
        "summary": "Candlelit natural wine flights, vinyl records, and tinned-fish boards.",
    },
    {
        "slug": "climbing",
        "name": "Apex Bouldering Collective",
        "primary_type": "climbing_gym",
        "rating": 4.8,
        "reviews": 870,
        "price_level": 2,
        "dlat": 0.028,
        "dlng": 0.020,
        "summary": "Freshly reset bouldering problems for beginners and regulars alike.",
    },
    {
        "slug": "cinema",
        "name": "Rialto Indie Cinema",
        "primary_type": "movie_theater",
        "rating": 4.8,
        "reviews": 1950,
        "price_level": 2,
        "dlat": -0.023,
        "dlng": -0.006,
        "summary": "Restored art-deco screen showing 35mm classics and new A24 releases.",
    },
    {
        "slug": "trail",
        "name": "Ridgecrest Scenic Trailhead",
        "primary_type": "hiking_area",
        "rating": 4.9,
        "reviews": 2760,
        "price_level": 0,
        "dlat": 0.045,
        "dlng": -0.032,
        "summary": "Moderate 5 km ridge loop with panoramic views and coastal redwoods.",
    },
    {
        "slug": "spa",
        "name": "Cedar & Steam Bathhouse",
        "primary_type": "spa",
        "rating": 4.7,
        "reviews": 540,
        "price_level": 3,
        "dlat": -0.027,
        "dlng": 0.024,
        "summary": "Nordic sauna circuit, cold plunge pools, and eucalyptus steam rooms.",
    },
    {
        "slug": "market",
        "name": "Harbor Artisans Market",
        "primary_type": "market",
        "rating": 4.6,
        "reviews": 1820,
        "price_level": 1,
        "dlat": 0.017,
        "dlng": 0.006,
        "summary": "Bustling indoor hall with street tacos, ceramics, and local flowers.",
    },
    {
        "slug": "jazz",
        "name": "Blue Note Listening Room",
        "primary_type": "concert_hall",
        "rating": 4.9,
        "reviews": 1480,
        "price_level": 3,
        "dlat": -0.014,
        "dlng": -0.025,
        "summary": "Acoustic jazz trios and audiophile sound in a warm wood-paneled room.",
    },
    {
        "slug": "tea",
        "name": "Kyoto Leaf Tea House",
        "primary_type": "tea_house",
        "rating": 4.8,
        "reviews": 430,
        "price_level": 1,
        "dlat": 0.003,
        "dlng": -0.009,
        "summary": "Ceremonial whisked matcha, hojicha lattes, and tranquil tatami booths.",
    },
    {
        "slug": "aquarium",
        "name": "Deep Blue Bay Aquarium",
        "primary_type": "aquarium",
        "rating": 4.7,
        "reviews": 5420,
        "price_level": 2,
        "dlat": 0.036,
        "dlng": 0.028,
        "summary": "Walk-through kelp forest tunnel, moon jellies, and playful sea otters.",
    },
]

_DEMO_CITIES: list[GeocodeResult] = [
    GeocodeResult(name="San Francisco, CA", address="San Francisco, California, USA", lat=37.7749, lng=-122.4194),
    GeocodeResult(name="New York, NY", address="New York, New York, USA", lat=40.7128, lng=-74.0060),
    GeocodeResult(name="Austin, TX", address="Austin, Texas, USA", lat=30.2672, lng=-97.7431),
    GeocodeResult(name="Chicago, IL", address="Chicago, Illinois, USA", lat=41.8781, lng=-87.6298),
    GeocodeResult(name="Seattle, WA", address="Seattle, Washington, USA", lat=47.6062, lng=-122.3321),
    GeocodeResult(name="London, UK", address="London, United Kingdom", lat=51.5074, lng=-0.1278),
    GeocodeResult(name="Tokyo, Japan", address="Tokyo, Japan", lat=35.6762, lng=139.6503),
]


class DemoPlacesClient:
    """Zero-key fallback generating realistic activities around the requested coordinates."""

    async def search_nearby(
        self,
        lat: float,
        lng: float,
        radius_km: float,
        available_minutes: int,
    ) -> list[Activity]:
        # Anchor slightly rounded so place_ids stay stable across nearby presses
        anchor_lat = round(lat, 2)
        anchor_lng = round(lng, 2)
        loc_hash = hashlib.sha256(f"{anchor_lat:.2f},{anchor_lng:.2f}".encode()).hexdigest()[:10]
        activities: list[Activity] = []

        for item in _DEMO_TEMPLATES:
            p_lat = anchor_lat + item["dlat"]
            p_lng = anchor_lng + item["dlng"]
            dist_km = round(haversine_km(lat, lng, p_lat, p_lng), 2)
            vibes, duration, label = infer_vibes_and_duration(item["primary_type"], [item["primary_type"]])
            bayes = compute_bayesian_rating(item["rating"], item["reviews"])
            place_id = f"demo_{loc_hash}_{item['slug']}"
            activities.append(
                Activity(
                    place_id=place_id,
                    name=item["name"],
                    address=f"Near {lat:.3f}, {lng:.3f} (Demo Mode)",
                    lat=p_lat,
                    lng=p_lng,
                    rating=item["rating"],
                    user_rating_count=item["reviews"],
                    bayesian_rating=bayes,
                    price_level=item["price_level"],
                    primary_type=item["primary_type"],
                    primary_type_label=label,
                    types=[item["primary_type"]],
                    vibes=vibes,
                    estimated_duration_min=duration,
                    open_now=True,
                    summary=item["summary"],
                    google_maps_uri=f"https://www.google.com/maps/search/?api=1&query={p_lat},{p_lng}",
                    website_uri=None,
                    source="demo",
                    distance_km=dist_km,
                )
            )
        return activities

    async def geocode(self, query: str) -> list[GeocodeResult]:
        q = query.strip().lower()
        matches = [c for c in _DEMO_CITIES if q in c.name.lower() or q in c.address.lower()]
        if matches:
            return matches[:5]
        osm_results = await nominatim_geocode(query)
        if osm_results:
            return osm_results
        return _DEMO_CITIES[:3]
