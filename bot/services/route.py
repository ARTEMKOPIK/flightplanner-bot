"""Построение маршрута по большому кругу и расчёт distances/ETE."""
from __future__ import annotations

import math
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Iterable, Sequence

from .airports import Airport, haversine_nm


@dataclass
class Waypoint:
    ident: str
    latitude: float
    longitude: float
    kind: str = "waypoint"  # airport | waypoint | top_of_climb | top_of_descent

    @property
    def lat(self) -> float:
        return self.latitude

    @property
    def lon(self) -> float:
        return self.longitude

    def as_dict(self) -> dict:
        return asdict(self)


@dataclass
class FlightPlan:
    departure: str
    arrival: str
    alternate: str = ""
    sid: str = ""
    star: str = ""
    route_string: str = "DCT"
    waypoints: list[Waypoint] = field(default_factory=list)
    distance_nm: float = 0.0
    ete_min: int = 0
    cruise_alt: int = 35000
    aircraft: str = ""
    callsign: str = ""
    passengers: int = 0
    fuel_kg: float = 0.0
    payload_kg: float = 0.0
    zfw_kg: float = 0.0
    tow_kg: float = 0.0
    landing_fuel_kg: float = 0.0
    wind_summary: str = ""
    weather_summary: str = ""
    source: str = "local"
    created_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat(timespec="seconds"))

    def to_dict(self) -> dict:
        data = asdict(self)
        return data

    @classmethod
    def from_dict(cls, data: dict) -> "FlightPlan":
        known = {f for f in cls.__dataclass_fields__}
        clean = {k: v for k, v in data.items() if k in known}
        wps = clean.get("waypoints") or []
        clean["waypoints"] = [
            w if isinstance(w, Waypoint) else Waypoint(**{k: w[k] for k in ("ident", "latitude", "longitude", "kind") if k in w})
            for w in wps
        ]
        return cls(**clean)


def initial_bearing(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dl = math.radians(lon2 - lon1)
    x = math.sin(dl) * math.cos(p2)
    y = math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dl)
    return (math.degrees(math.atan2(x, y)) + 360) % 360


def intermediate_point(lat1: float, lon1: float, lat2: float, lon2: float, fraction: float) -> tuple[float, float]:
    """Точка на ортодромии на доле fraction (0..1) пути."""
    p1, l1, p2, l2 = map(math.radians, (lat1, lon1, lat2, lon2))
    d = 2 * math.asin(
        min(
            1.0,
            math.sqrt(
                math.sin((p2 - p1) / 2) ** 2
                + math.cos(p1) * math.cos(p2) * math.sin((l2 - l1) / 2) ** 2
            ),
        )
    )
    if d == 0:
        return lat1, lon1
    a = math.sin((1 - fraction) * d) / math.sin(d)
    b = math.sin(fraction * d) / math.sin(d)
    x = a * math.cos(p1) * math.cos(l1) + b * math.cos(p2) * math.cos(l2)
    y = a * math.cos(p1) * math.sin(l1) + b * math.cos(p2) * math.sin(l2)
    z = a * math.sin(p1) + b * math.sin(p2)
    return math.degrees(math.atan2(z, math.hypot(x, y))), math.degrees(math.atan2(y, x))


def point_in_polygon(lat: float, lon: float, polygon: Sequence[tuple[float, float]]) -> bool:
    inside = False
    n = len(polygon)
    if n < 3:
        return False
    j = n - 1
    for i in range(n):
        xi, yi = polygon[i][1], polygon[i][0]  # lon, lat
        xj, yj = polygon[j][1], polygon[j][0]
        if ((yi > lat) != (yj > lat)) and lon < (xj - xi) * (lat - yi) / ((yj - yi) or 1e-12) + xi:
            inside = not inside
        j = i
    return inside


def build_route(
    departure: Airport,
    arrival: Airport,
    waypoints: Iterable[tuple[str, float, float]] | None = None,
    *,
    sid: str = "",
    star: str = "",
    cruise_alt: int = 35000,
    aircraft: str = "",
    callsign: str = "",
    passengers: int = 0,
    fuel_kg: float = 0.0,
    cruise_kts: float = 450.0,
    taxi_min: int = 15,
    avoid_polygons: Sequence[Sequence[tuple[float, float]]] | None = None,
) -> FlightPlan:
    """Построить план: пользовательские точки или автоматическая ортодромия.

    avoid_polygons — список полигонов (lat, lon) запретных зон. Если точки
    автоматического маршрута попадают в полигон, они смещаются в сторону.
    """
    points: list[Waypoint] = [
        Waypoint(departure.ident, departure.latitude, departure.longitude, "airport")
    ]
    if waypoints:
        for ident, lat, lon in waypoints:
            points.append(Waypoint(str(ident).upper(), float(lat), float(lon), "waypoint"))
    else:
        total_nm = haversine_nm(
            departure.latitude, departure.longitude, arrival.latitude, arrival.longitude
        )
        steps = max(1, int(total_nm // 250))
        for i in range(1, steps):
            frac = i / steps
            lat, lon = intermediate_point(
                departure.latitude, departure.longitude, arrival.latitude, arrival.longitude, frac
            )
            lat, lon = _avoid_polygons(lat, lon, avoid_polygons)
            points.append(Waypoint(f"WP{i:02d}", round(lat, 5), round(lon, 5), "waypoint"))
    points.append(Waypoint(arrival.ident, arrival.latitude, arrival.longitude, "airport"))

    distance = 0.0
    for a, b in zip(points, points[1:]):
        distance += haversine_nm(a.latitude, a.longitude, b.latitude, b.longitude)

    ete = int(round((distance / max(cruise_kts, 1.0)) * 60)) + max(0, int(taxi_min))
    route_parts: list[str] = []
    if sid:
        route_parts.append(sid.upper())
    route_parts.append("DCT")
    if waypoints:
        route_parts.append(" ".join(w.ident for w in points[1:-1]))
        route_parts.append("DCT")
    if star:
        route_parts.append(star.upper())
    route = " ".join(part for part in route_parts if part).replace("  ", " ").strip()

    return FlightPlan(
        departure=departure.ident,
        arrival=arrival.ident,
        sid=sid.upper(),
        star=star.upper(),
        route_string=route or "DCT",
        waypoints=points,
        distance_nm=round(distance, 1),
        ete_min=ete,
        cruise_alt=int(cruise_alt),
        aircraft=aircraft,
        callsign=callsign,
        passengers=passengers,
        fuel_kg=fuel_kg,
    )


def _avoid_polygons(
    lat: float,
    lon: float,
    polygons: Sequence[Sequence[tuple[float, float]]] | None,
) -> tuple[float, float]:
    if not polygons:
        return lat, lon
    for _ in range(5):
        shifted = False
        for poly in polygons:
            if point_in_polygon(lat, lon, poly):
                lats = [p[0] for p in poly]
                center_lat = (min(lats) + max(lats)) / 2
                lat = max(lats) + 0.35 if lat >= center_lat else min(lats) - 0.35
                shifted = True
        if not shifted:
            break
    return lat, lon


def format_duration(minutes: int) -> str:
    minutes = max(0, int(minutes))
    return f"{minutes // 60} ч {minutes % 60:02d} мин"
