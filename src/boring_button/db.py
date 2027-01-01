from __future__ import annotations

import json
import math
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterator

from .models import Activity, FeedbackAction, GeocodeResult, InteractionRecord
from .places import haversine_km
from .recommender import BanditState


SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS profiles (
    profile_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    bandit_state_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS activities (
    place_id TEXT PRIMARY KEY,
    payload_json TEXT NOT NULL,
    lat REAL NOT NULL,
    lng REAL NOT NULL,
    source TEXT NOT NULL,
    fetched_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS search_cache (
    cache_key TEXT PRIMARY KEY,
    place_ids_json TEXT NOT NULL,
    fetched_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS fetched_areas (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source TEXT NOT NULL,
    lat REAL NOT NULL,
    lng REAL NOT NULL,
    radius_km REAL NOT NULL,
    is_capped INTEGER NOT NULL DEFAULT 0,
    fetched_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_fetched_areas_source_time
    ON fetched_areas(source, fetched_at DESC);

CREATE TABLE IF NOT EXISTS geocode_cache (
    query_norm TEXT PRIMARY KEY,
    results_json TEXT NOT NULL,
    fetched_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS interactions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    profile_id TEXT NOT NULL,
    place_id TEXT NOT NULL,
    action TEXT NOT NULL,
    reward REAL NOT NULL,
    available_minutes INTEGER NOT NULL,
    distance_km REAL NOT NULL,
    created_at TEXT NOT NULL,
    FOREIGN KEY (profile_id) REFERENCES profiles(profile_id)
);

CREATE INDEX IF NOT EXISTS idx_interactions_profile_time
    ON interactions(profile_id, created_at DESC);
"""


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


class Database:
    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(SCHEMA_SQL)
            # Migrate existing fetched_areas tables created before is_capped was added
            cols = {row["name"] for row in conn.execute("PRAGMA table_info(fetched_areas)").fetchall()}
            if "is_capped" not in cols:
                conn.execute("ALTER TABLE fetched_areas ADD COLUMN is_capped INTEGER NOT NULL DEFAULT 0")
            # Ensure default profile exists
            now = _utc_now()
            conn.execute(
                """
                INSERT OR IGNORE INTO profiles (profile_id, name, bandit_state_json, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                ("default", "My Profile", BanditState.fresh().to_json(), now, now),
            )

    def ensure_profile(self, profile_id: str, name: str | None = None) -> tuple[str, BanditState]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT name, bandit_state_json FROM profiles WHERE profile_id = ?",
                (profile_id,),
            ).fetchone()
            if row:
                return row["name"], BanditState.from_json(row["bandit_state_json"])

            display_name = name or (
                "My Profile" if profile_id == "default" else profile_id.replace("_", " ").title()
            )
            state = BanditState.fresh()
            now = _utc_now()
            conn.execute(
                """
                INSERT INTO profiles (profile_id, name, bandit_state_json, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (profile_id, display_name, state.to_json(), now, now),
            )
            return display_name, state

    def list_profiles(self) -> list[dict[str, str]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT profile_id, name, created_at FROM profiles ORDER BY created_at ASC"
            ).fetchall()
            return [dict(row) for row in rows]

    def save_bandit_state(self, profile_id: str, state: BanditState) -> None:
        with self._connect() as conn:
            conn.execute(
                "UPDATE profiles SET bandit_state_json = ?, updated_at = ? WHERE profile_id = ?",
                (state.to_json(), _utc_now(), profile_id),
            )

    def reset_profile(self, profile_id: str) -> None:
        with self._connect() as conn:
            conn.execute(
                "UPDATE profiles SET bandit_state_json = ?, updated_at = ? WHERE profile_id = ?",
                (BanditState.fresh().to_json(), _utc_now(), profile_id),
            )
            conn.execute("DELETE FROM interactions WHERE profile_id = ?", (profile_id,))

    def upsert_activities(self, activities: list[Activity]) -> None:
        if not activities:
            return
        now = _utc_now()
        with self._connect() as conn:
            conn.executemany(
                """
                INSERT INTO activities (place_id, payload_json, lat, lng, source, fetched_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(place_id) DO UPDATE SET
                    payload_json = excluded.payload_json,
                    lat = excluded.lat,
                    lng = excluded.lng,
                    source = excluded.source,
                    fetched_at = excluded.fetched_at
                """,
                [
                    (
                        act.place_id,
                        act.model_dump_json(),
                        act.lat,
                        act.lng,
                        act.source,
                        now,
                    )
                    for act in activities
                ],
            )

    def get_activity(self, place_id: str) -> Activity | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT payload_json FROM activities WHERE place_id = ?",
                (place_id,),
            ).fetchone()
            if not row:
                return None
            return Activity.model_validate_json(row["payload_json"])

    def get_cached_search_with_age(
        self, cache_key: str, ttl_hours: float = 24.0
    ) -> tuple[list[Activity], float] | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT place_ids_json, fetched_at FROM search_cache WHERE cache_key = ?",
                (cache_key,),
            ).fetchone()
            if not row:
                return None
            fetched_at = datetime.fromisoformat(row["fetched_at"])
            age_seconds = (datetime.now(timezone.utc) - fetched_at).total_seconds()
            if age_seconds > timedelta(hours=ttl_hours).total_seconds():
                return None
            place_ids: list[str] = json.loads(row["place_ids_json"])
            if not place_ids:
                return [], age_seconds
            placeholders = ",".join("?" for _ in place_ids)
            act_rows = conn.execute(
                f"SELECT payload_json FROM activities WHERE place_id IN ({placeholders})",
                place_ids,
            ).fetchall()
            return [Activity.model_validate_json(r["payload_json"]) for r in act_rows], age_seconds

    def get_cached_search(self, cache_key: str, ttl_hours: float = 24.0) -> list[Activity] | None:
        result = self.get_cached_search_with_age(cache_key, ttl_hours=ttl_hours)
        return result[0] if result is not None else None

    def save_search_cache(self, cache_key: str, activities: list[Activity]) -> None:
        self.upsert_activities(activities)
        place_ids = [act.place_id for act in activities]
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO search_cache (cache_key, place_ids_json, fetched_at)
                VALUES (?, ?, ?)
                ON CONFLICT(cache_key) DO UPDATE SET
                    place_ids_json = excluded.place_ids_json,
                    fetched_at = excluded.fetched_at
                """,
                (cache_key, json.dumps(place_ids), _utc_now()),
            )

    def record_fetched_area(
        self,
        source: str,
        lat: float,
        lng: float,
        radius_km: float,
        is_capped: bool = False,
    ) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO fetched_areas (source, lat, lng, radius_km, is_capped, fetched_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (source, lat, lng, radius_km, 1 if is_capped else 0, _utc_now()),
            )

    def area_coverage(
        self,
        source: str,
        lat: float,
        lng: float,
        radius_km: float,
        ttl_hours: float = 168.0,
    ) -> tuple[bool, bool]:
        """Return (is_covered, capped_only) for fresh fetched circles containing (lat, lng, radius_km)."""
        cutoff = (datetime.now(timezone.utc) - timedelta(hours=ttl_hours)).isoformat()
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT lat, lng, radius_km, is_capped
                FROM fetched_areas
                WHERE source = ? AND fetched_at >= ?
                ORDER BY id DESC
                LIMIT 100
                """,
                (source, cutoff),
            ).fetchall()

        covered_capped = False
        for row in rows:
            center_dist = haversine_km(lat, lng, float(row["lat"]), float(row["lng"]))
            if center_dist + radius_km <= float(row["radius_km"]) + 1e-6:
                if not row["is_capped"]:
                    return True, False
                covered_capped = True
        return (True, True) if covered_capped else (False, False)

    def is_area_covered(
        self,
        source: str,
        lat: float,
        lng: float,
        radius_km: float,
        ttl_hours: float = 168.0,
    ) -> bool:
        """Return True if a fresh fetched circle geometrically contains (lat, lng, radius_km)."""
        return self.area_coverage(source, lat, lng, radius_km, ttl_hours=ttl_hours)[0]

    def get_nearby_activities(
        self,
        source: str,
        lat: float,
        lng: float,
        radius_km: float,
        ttl_hours: float = 168.0,
    ) -> list[tuple[Activity, float]]:
        """Query fresh cached activities within radius_km, returning (activity, age_seconds)."""
        now = datetime.now(timezone.utc)
        cutoff = (now - timedelta(hours=ttl_hours)).isoformat()
        # Coarse bounding box in degrees (~111 km per degree of latitude)
        lat_delta = (radius_km / 111.0) + 0.02
        cos_lat = max(0.1, abs(math.cos(math.radians(lat))))
        lng_delta = (radius_km / (111.0 * cos_lat)) + 0.02

        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT payload_json, fetched_at
                FROM activities
                WHERE source = ?
                  AND fetched_at >= ?
                  AND lat BETWEEN ? AND ?
                  AND lng BETWEEN ? AND ?
                """,
                (source, cutoff, lat - lat_delta, lat + lat_delta, lng - lng_delta, lng + lng_delta),
            ).fetchall()

        results: list[tuple[Activity, float]] = []
        for row in rows:
            act = Activity.model_validate_json(row["payload_json"])
            dist = haversine_km(lat, lng, act.lat, act.lng)
            if dist <= radius_km:
                age_sec = (now - datetime.fromisoformat(row["fetched_at"])).total_seconds()
                results.append((act.model_copy(update={"distance_km": round(dist, 2)}), age_sec))
        return results

    def get_cached_geocode(self, query: str, ttl_days: int = 30) -> list[GeocodeResult] | None:
        key = " ".join(query.strip().lower().split())
        with self._connect() as conn:
            row = conn.execute(
                "SELECT results_json, fetched_at FROM geocode_cache WHERE query_norm = ?",
                (key,),
            ).fetchone()
            if not row:
                return None
            fetched_at = datetime.fromisoformat(row["fetched_at"])
            if datetime.now(timezone.utc) - fetched_at > timedelta(days=ttl_days):
                return None
            raw = json.loads(row["results_json"])
            return [GeocodeResult.model_validate(item) for item in raw]

    def save_geocode_cache(self, query: str, results: list[GeocodeResult]) -> None:
        key = " ".join(query.strip().lower().split())
        payload = json.dumps([item.model_dump() for item in results])
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO geocode_cache (query_norm, results_json, fetched_at)
                VALUES (?, ?, ?)
                ON CONFLICT(query_norm) DO UPDATE SET
                    results_json = excluded.results_json,
                    fetched_at = excluded.fetched_at
                """,
                (key, payload, _utc_now()),
            )

    def record_interaction(
        self,
        profile_id: str,
        place_id: str,
        action: FeedbackAction,
        reward: float,
        available_minutes: int,
        distance_km: float,
    ) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO interactions (
                    profile_id, place_id, action, reward, available_minutes, distance_km, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    profile_id,
                    place_id,
                    action.value,
                    reward,
                    available_minutes,
                    distance_km,
                    _utc_now(),
                ),
            )

    def get_recent_penalties(self, profile_id: str, limit: int = 40) -> dict[str, float]:
        """Penalize recently shown/disliked spots so the button stays fresh."""
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT place_id, action
                FROM interactions
                WHERE profile_id = ?
                ORDER BY id DESC
                LIMIT ?
                """,
                (profile_id, limit),
            ).fetchall()

        penalties: dict[str, float] = {}
        for idx, row in enumerate(rows):
            place_id = row["place_id"]
            action = row["action"]
            recency_weight = max(0.25, 1.0 - idx / max(limit, 1))
            if action == FeedbackAction.not_for_me.value:
                penalties[place_id] = max(penalties.get(place_id, 0.0), 3.0)
            elif action == FeedbackAction.skip.value:
                penalties[place_id] = max(penalties.get(place_id, 0.0), 1.2 * recency_weight)
            elif action == FeedbackAction.lets_go.value:
                # Slight cooldown so you don't get the exact same place twice in a row
                penalties[place_id] = max(penalties.get(place_id, 0.0), 0.7 * recency_weight)
        return penalties

    def get_recent_history(self, profile_id: str, limit: int = 15) -> list[InteractionRecord]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT i.place_id, i.action, i.reward, i.created_at, a.payload_json
                FROM interactions i
                LEFT JOIN activities a ON i.place_id = a.place_id
                WHERE i.profile_id = ?
                ORDER BY i.id DESC
                LIMIT ?
                """,
                (profile_id, limit),
            ).fetchall()

        records: list[InteractionRecord] = []
        for row in rows:
            name = row["place_id"]
            type_label = "Activity"
            if row["payload_json"]:
                act = Activity.model_validate_json(row["payload_json"])
                name = act.name
                type_label = act.primary_type_label
            records.append(
                InteractionRecord(
                    place_id=row["place_id"],
                    name=name,
                    primary_type_label=type_label,
                    action=FeedbackAction(row["action"]),
                    reward=float(row["reward"]),
                    created_at=row["created_at"],
                )
            )
        return records
