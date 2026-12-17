"""Интеграция с SimBrief API: получение готового OFP и преобразование в FlightPlan."""
from __future__ import annotations

import asyncio
import json
import urllib.parse
import urllib.request
from typing import Any

from ..config import Settings, get_settings
from .airports import Airport
from .route import FlightPlan, Waypoint

SIMBRIEF_FETCHER = "https://www.simbrief.com/api/xml.fetcher.php"
SIMBRIEF_V1 = "https://api.simbrief.com/api/v1/generate"


class SimBriefError(RuntimeError):
    pass


def _num(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _as_airport(block: dict[str, Any], fallback: str) -> Airport:
    ident = block.get("icao_code") or block.get("icao") or block.get("iata_code") or fallback
    return Airport(
        ident=str(ident).upper(),
        name=str(block.get("name") or ident),
        latitude=_num(block.get("lat") or block.get("latitude")),
        longitude=_num(block.get("lon") or block.get("longitude")),
        municipality=str(block.get("city") or ""),
        country=str(block.get("country") or ""),
        iata=str(block.get("iata_code") or ""),
    )


def parse_ofp(data: dict[str, Any]) -> FlightPlan:
    """Разобрать JSON-ответ SimBrief (xml.fetcher.php?json=1)."""
    if not isinstance(data, dict):
        raise SimBriefError("SimBrief вернул неожиданный формат ответа")
    fetch = data.get("fetch") or {}
    if str(fetch.get("status", "")).lower() in ("error", "fail"):
        raise SimBriefError(str(fetch.get("message") or "Ошибка SimBrief"))
    if data.get("status") == "error" or data.get("error"):
        raise SimBriefError(str(data.get("error") or data.get("message") or "Ошибка SimBrief"))

    origin_data = data.get("origin") or {}
    dest_data = data.get("destination") or {}
    alt_data = data.get("alternate") or {}
    if not origin_data or not dest_data:
        raise SimBriefError("В ответе SimBrief нет данных о вылете/прилёте")
    origin = _as_airport(origin_data, "????")
    destination = _as_airport(dest_data, "????")
    alternate = _as_airport(alt_data, "") if alt_data else None

    general = data.get("general") or {}
    atc = data.get("atc") or {}
    fuel = data.get("fuel") or {}
    weights = data.get("weights") or {}
    times = data.get("times") or {}
    navlog = data.get("navlog") or {}
    fixes = navlog.get("fix") or []
    if isinstance(fixes, dict):
        fixes = [fixes]

    waypoints: list[Waypoint] = [
        Waypoint(origin.ident, origin.latitude, origin.longitude, "airport")
    ]
    for fix in fixes:
        ident = str(fix.get("ident") or fix.get("name") or "").strip()
        if not ident:
            continue
        if waypoints and waypoints[-1].ident == ident.upper():
            continue
        lat = _num(fix.get("pos_lat") or fix.get("lat"))
        lon = _num(fix.get("pos_long") or fix.get("lon"))
        kind = "waypoint"
        if ident.upper() in (origin.ident, destination.ident):
            kind = "airport"
        waypoints.append(Waypoint(ident.upper(), lat, lon, kind))
    if not fixes:
        waypoints.append(Waypoint(destination.ident, destination.latitude, destination.longitude, "airport"))
    elif waypoints[-1].ident != destination.ident:
        waypoints.append(Waypoint(destination.ident, destination.latitude, destination.longitude, "airport"))

    route_string = str(general.get("route") or general.get("route_ifps") or "DCT").strip()
    sid = ""
    star = ""
    sid_raw = general.get("sid_ident") or (data.get("origin") or {}).get("sid_ident")
    star_raw = general.get("star_ident") or (data.get("destination") or {}).get("star_ident")
    if sid_raw:
        sid = str(sid_raw)
    if star_raw:
        star = str(star_raw)

    block_fuel = _num(fuel.get("plan_ramp") or fuel.get("block") or weights.get("fuel"))
    taxi_fuel = _num(fuel.get("taxi"))
    trip_fuel = _num(fuel.get("enroute_burn"))
    passengers = int(_num(weights.get("pax_count") or weights.get("pax_count_actual"), 0))
    payload = _num(weights.get("payload"))
    distance = _num(general.get("distance") or general.get("route_distance") or general.get("air_distance"))
    if distance <= 0 and len(waypoints) > 1:
        from .airports import haversine_nm

        distance = sum(
            haversine_nm(a.latitude, a.longitude, b.latitude, b.longitude)
            for a, b in zip(waypoints, waypoints[1:])
        )

    plan = FlightPlan(
        departure=origin.ident,
        arrival=destination.ident,
        alternate=alternate.ident if alternate else str(alt_data.get("icao_code") or ""),
        sid=sid,
        star=star,
        route_string=route_string,
        waypoints=waypoints,
        distance_nm=round(distance, 1),
        ete_min=int(round(_num(times.get("est_time_enroute") or times.get("est_time", 0)) / 60)),
        cruise_alt=int(_num(general.get("initial_altitude") or general.get("cruise_altitude"), 35000)),
        aircraft=str(general.get("aircraft_icao") or general.get("aircraft") or ""),
        callsign=str(atc.get("callsign") or general.get("callsign") or ""),
        passengers=passengers,
        fuel_kg=round(block_fuel, 0),
        payload_kg=round(payload, 0),
        zfw_kg=round(_num(weights.get("zero_fuel_weight")), 0),
        tow_kg=round(_num(weights.get("est_tow") or weights.get("takeoff_weight")), 0),
        landing_fuel_kg=round(max(0.0, block_fuel - taxi_fuel - trip_fuel), 0),
        source="simbrief",
    )
    if not plan.callsign:
        plan.callsign = str(general.get("callsign") or f"{origin.ident[:2]}001")
    return plan


def _build_url(settings: Settings, orig: str, dest: str, aircraft: str, username: str | None) -> str:
    base = SIMBRIEF_FETCHER
    params: dict[str, str] = {
        "json": "1",
        "orig": orig.upper(),
        "dest": dest.upper(),
    }
    user = (username or settings.simbrief_username or settings.simbrief_key).strip()
    if user:
        params["username"] = user
    if aircraft:
        params["type"] = aircraft
    if settings.simbrief_key:
        params["api_key"] = settings.simbrief_key
    return f"{base}?{urllib.parse.urlencode(params)}"


def fetch_simbrief_sync(
    orig: str,
    dest: str,
    aircraft: str = "",
    username: str | None = None,
    settings: Settings | None = None,
) -> dict[str, Any]:
    settings = settings or get_settings()
    if not (username or settings.simbrief_username or settings.simbrief_key):
        raise SimBriefError("Не задан SIMBRIEF_USERNAME или SIMBRIEF_API_KEY")
    url = _build_url(settings, orig, dest, aircraft, username)
    headers = {"User-Agent": "flightplanner-bot/1.0", "Accept": "application/json"}
    if settings.simbrief_key:
        headers["Authorization"] = f"Bearer {settings.simbrief_key}"
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=settings.request_timeout) as response:
            body = response.read().decode("utf-8", errors="replace")
    except Exception as exc:
        raise SimBriefError(f"Не удалось связаться с SimBrief: {exc}") from exc
    try:
        return json.loads(body)
    except ValueError as exc:
        raise SimBriefError("SimBrief вернул некорректный JSON") from exc


async def fetch_flightplan(
    orig: str,
    dest: str,
    aircraft: str = "",
    username: str | None = None,
    settings: Settings | None = None,
) -> FlightPlan:
    settings = settings or get_settings()
    data = await asyncio.to_thread(
        fetch_simbrief_sync, orig, dest, aircraft, username, settings
    )
    return parse_ofp(data)


async def fetch_latest(
    username: str | None = None,
    settings: Settings | None = None,
) -> FlightPlan:
    """Получить последний сгенерированный план пользователя SimBrief."""
    settings = settings or get_settings()
    user = (username or settings.simbrief_username or settings.simbrief_key).strip()
    if not user:
        raise SimBriefError("Не задан SimBrief username")
    params: dict[str, str] = {"json": "1", "username": user}
    if settings.simbrief_key:
        params["api_key"] = settings.simbrief_key
    url = f"{SIMBRIEF_FETCHER}?{urllib.parse.urlencode(params)}"
    headers = {"User-Agent": "flightplanner-bot/1.0", "Accept": "application/json"}
    if settings.simbrief_key:
        headers["Authorization"] = f"Bearer {settings.simbrief_key}"

    def _load() -> dict[str, Any]:
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=settings.request_timeout) as response:
            return json.loads(response.read().decode("utf-8", errors="replace"))

    try:
        data = await asyncio.to_thread(_load)
    except Exception as exc:
        raise SimBriefError(f"Не удалось связаться с SimBrief: {exc}") from exc
    return parse_ofp(data)
