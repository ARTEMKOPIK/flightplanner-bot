"""Конфигурация приложения, читаемая из переменных окружения."""
from __future__ import annotations

import os
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path


def _int(name: str, default: int) -> int:
    value = os.getenv(name)
    if not value:
        return default
    try:
        return int(value)
    except ValueError:
        return default


@dataclass(frozen=True)
class Settings:
    bot_token: str = ""
    simbrief_key: str = ""
    simbrief_username: str = ""
    db_path: str = "data/flightplanner.sqlite3"
    request_timeout: int = 15
    weather_base_url: str = "https://aviationweather.gov/api/data"
    airports_csv: str = ""
    log_level: str = "INFO"

    @property
    def simbrief_configured(self) -> bool:
        return bool(self.simbrief_username)

    @property
    def db_file(self) -> Path:
        return Path(self.db_path)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings(
        bot_token=os.getenv("BOT_TOKEN", "").strip(),
        simbrief_key=os.getenv("SIMBRIEF_API_KEY", "").strip(),
        simbrief_username=os.getenv("SIMBRIEF_USERNAME", "").strip(),
        db_path=os.getenv("DB_PATH", "data/flightplanner.sqlite3").strip(),
        request_timeout=_int("REQUEST_TIMEOUT", 15),
        weather_base_url=os.getenv(
            "WEATHER_BASE_URL", "https://aviationweather.gov/api/data"
        ).rstrip("/"),
        airports_csv=os.getenv("AIRPORTS_CSV", "").strip(),
        log_level=os.getenv("LOG_LEVEL", "INFO").upper(),
    )


def reset_settings_cache() -> None:
    """Сбросить кеш (используется в тестах и при перезагрузке конфигурации)."""
    get_settings.cache_clear()
