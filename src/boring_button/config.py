from __future__ import annotations

from pathlib import Path
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    google_places_api_key: str = ""
    boring_button_db_path: str = "data/boring_button.db"
    boring_button_default_lat: float = 37.7749
    boring_button_default_lng: float = -122.4194
    boring_button_cache_ttl_hours: int = 24

    @property
    def has_google_places_key(self) -> bool:
        return bool(self.google_places_api_key and self.google_places_api_key.strip())

    @property
    def resolved_db_path(self) -> Path:
        return Path(self.boring_button_db_path)


def get_settings() -> Settings:
    return Settings()
