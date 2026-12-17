"""Поиск аэродромов по открытой базе OurAirports с встроенным резервом."""
from __future__ import annotations

import csv
import io
import math
import urllib.request
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Iterable

OURAIRPORTS_URL = "https://davidmegginson.github.io/ourairports-data/airports.csv"


@dataclass(frozen=True)
class Airport:
    ident: str
    name: str
    latitude: float
    longitude: float
    elevation_ft: int = 0
    municipality: str = ""
    country: str = ""
    iata: str = ""
    type: str = "large_airport"

    @property
    def lat(self) -> float:
        return self.latitude

    @property
    def lon(self) -> float:
        return self.longitude

    def as_dict(self) -> dict:
        return {
            "ident": self.ident,
            "name": self.name,
            "latitude": self.latitude,
            "longitude": self.longitude,
            "elevation_ft": self.elevation_ft,
            "municipality": self.municipality,
            "country": self.country,
            "iata": self.iata,
            "type": self.type,
        }


# Небольшой резерв на случай отсутствия CSV и доступа в сеть.
DEMO_AIRPORTS: tuple[Airport, ...] = (
    Airport("UUEE", "Sheremetyevo International Airport", 55.9726, 37.4146, 622, "Moscow", "RU", "SVO"),
    Airport("UUDD", "Domodedovo International Airport", 55.4088, 37.9063, 588, "Moscow", "RU", "DME"),
    Airport("ULLI", "Pulkovo Airport", 59.8003, 30.2625, 79, "Saint Petersburg", "RU", "LED"),
    Airport("UWGG", "Strigino International Airport", 56.2301, 43.7840, 256, "Nizhny Novgorod", "RU", "GOJ"),
    Airport("URSS", "Sochi International Airport", 43.4499, 39.9566, 89, "Sochi", "RU", "AER"),
    Airport("EGLL", "London Heathrow Airport", 51.4706, -0.4619, 83, "London", "GB", "LHR"),
    Airport("EGKK", "London Gatwick Airport", 51.1481, -0.1903, 202, "London", "GB", "LGW"),
    Airport("LFPG", "Charles de Gaulle International Airport", 49.0128, 2.5500, 392, "Paris", "FR", "CDG"),
    Airport("EDDF", "Frankfurt am Main Airport", 50.0333, 8.5706, 364, "Frankfurt", "DE", "FRA"),
    Airport("EDDM", "Munich Airport", 48.3538, 11.7861, 1487, "Munich", "DE", "MUC"),
    Airport("LSZH", "Zurich Airport", 47.4647, 8.5492, 1416, "Zurich", "CH", "ZRH"),
    Airport("EHAM", "Amsterdam Airport Schiphol", 52.3086, 4.7639, -11, "Amsterdam", "NL", "AMS"),
    Airport("LEMD", "Adolfo Suarez Madrid-Barajas Airport", 40.4719, -3.5626, 1998, "Madrid", "ES", "MAD"),
    Airport("OMDB", "Dubai International Airport", 25.2528, 55.3644, 62, "Dubai", "AE", "DXB"),
    Airport("KJFK", "John F. Kennedy International Airport", 40.6398, -73.7789, 13, "New York", "US", "JFK"),
    Airport("KLAX", "Los Angeles International Airport", 33.9425, -118.4081, 125, "Los Angeles", "US", "LAX"),
    Airport("KSEA", "Seattle-Tacoma International Airport", 47.4490, -122.3093, 433, "Seattle", "US", "SEA"),
    Airport("KORD", "Chicago O'Hare International Airport", 41.9786, -87.9048, 672, "Chicago", "US", "ORD"),
    Airport("ZBAA", "Beijing Capital International Airport", 40.0801, 116.5846, 116, "Beijing", "CN", "PEK"),
    Airport("RJTT", "Tokyo Haneda Airport", 35.5523, 139.7798, 35, "Tokyo", "JP", "HND"),
    Airport("WSSS", "Singapore Changi Airport", 1.3592, 103.9894, 22, "Singapore", "SG", "SIN"),
    Airport("YSSY", "Sydney Kingsford Smith Airport", -33.9461, 151.1772, 21, "Sydney", "AU", "SYD"),
)


def _parse_int(value: str, default: int = 0) -> int:
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return default


def _parse_float(value: str) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def parse_airports_csv(text: str) -> list[Airport]:
    reader = csv.DictReader(io.StringIO(text))
    result: list[Airport] = []
    for row in reader:
        ident = (row.get("ident") or row.get("gps_code") or "").strip().upper()
        if not ident:
            continue
        lat = _parse_float(row.get("latitude_deg", ""))
        lon = _parse_float(row.get("longitude_deg", ""))
        if not (-90 <= lat <= 90 and -180 <= lon <= 180) or (lat == 0 and lon == 0):
            continue
        result.append(
            Airport(
                ident=ident,
                name=(row.get("name") or ident).strip(),
                latitude=lat,
                longitude=lon,
                elevation_ft=_parse_int(row.get("elevation_ft", "")),
                municipality=(row.get("municipality") or "").strip(),
                country=(row.get("iso_country") or "").strip().upper(),
                iata=(row.get("iata_code") or "").strip().upper(),
                type=(row.get("type") or "airport").strip(),
            )
        )
    return result


BUNDLED_CSV = Path(__file__).resolve().parents[2] / "data" / "airports.csv.gz"


def _read_airports_text(path: Path) -> str:
    if path.suffix == ".gz":
        import gzip

        with gzip.open(path, "rt", encoding="utf-8-sig") as handle:
            return handle.read()
    return path.read_text(encoding="utf-8-sig")


@lru_cache(maxsize=8)
def load_airports(csv_path: str = "") -> tuple[Airport, ...]:
    """Загрузить справочник из CSV (или из встроенной сжатой базы).

    Порядок: явный путь из AIRPORTS_CSV, затем встроенная база
    ``data/airports.csv.gz``, затем короткий резервный список.
    """
    candidates: list[Path] = []
    if csv_path:
        candidates.append(Path(csv_path))
    candidates.append(BUNDLED_CSV)
    for path in candidates:
        try:
            if not path.exists():
                continue
            airports = parse_airports_csv(_read_airports_text(path))
        except (OSError, ValueError, EOFError):
            continue
        if airports:
            return tuple(airports)
    return DEMO_AIRPORTS


class AirportIndex:
    """Индекс для быстрого поиска по ICAO/IATA/названию/городу."""

    def __init__(self, airports: Iterable[Airport]) -> None:
        self.airports = tuple(airports)
        self._by_ident: dict[str, Airport] = {}
        self._by_iata: dict[str, Airport] = {}
        for ap in self.airports:
            self._by_ident.setdefault(ap.ident.upper(), ap)
            if ap.iata:
                self._by_iata.setdefault(ap.iata.upper(), ap)

    def get(self, code: str) -> Airport | None:
        if not code:
            return None
        key = code.strip().upper()
        return self._by_ident.get(key) or self._by_iata.get(key)

    def search(self, query: str, limit: int = 10) -> list[Airport]:
        q = (query or "").strip().lower()
        if not q:
            return []
        type_rank = {"large_airport": 0, "medium_airport": 1, "small_airport": 2}
        scored: list[tuple[int, int, int, Airport]] = []
        for ap in self.airports:
            fields = [v.lower() for v in (ap.ident, ap.iata, ap.name, ap.municipality) if v]
            if any(q == f for f in fields):
                bucket = 0
            elif any(f.startswith(q) for f in fields):
                bucket = 1
            elif q in " ".join(fields):
                bucket = 2
            else:
                continue
            scored.append((bucket, type_rank.get(ap.type, 3), 0 if ap.iata else 1, ap))
            if bucket == 0 and len(scored) >= 50:
                break
        scored.sort(key=lambda item: item[:3])
        return [item[3] for item in scored[: max(0, limit)]]

    def nearest(self, lat: float, lon: float, limit: int = 5) -> list[Airport]:
        return sorted(
            self.airports,
            key=lambda ap: haversine_nm(lat, lon, ap.latitude, ap.longitude),
        )[: max(0, limit)]


def haversine_nm(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Расстояние по большому кругу в морских милях."""
    radius_nm = 3440.065
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * radius_nm * math.asin(min(1.0, math.sqrt(a)))


@lru_cache(maxsize=8)
def get_index(csv_path: str = "") -> AirportIndex:
    return AirportIndex(load_airports(csv_path))


def find_airport(code: str, csv_path: str = "") -> Airport | None:
    return get_index(csv_path).get(code)


def search_airports(query: str, limit: int = 10, csv_path: str = "") -> list[Airport]:
    return get_index(csv_path).search(query, limit)


def download_ourairports(destination: str | Path, timeout: int = 30) -> Path:
    """Скачать актуальный CSV OurAirports (для команды обновления базы)."""
    dest = Path(destination)
    dest.parent.mkdir(parents=True, exist_ok=True)
    with urllib.request.urlopen(OURAIRPORTS_URL, timeout=timeout) as response:
        data = response.read()
    dest.write_bytes(data)
    return dest
