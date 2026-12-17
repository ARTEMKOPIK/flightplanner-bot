"""METAR/TAF с aviationweather.gov и разбор погоды, включая расчёт ветра по ВПП."""
from __future__ import annotations

import asyncio
import json
import re
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Sequence

from ..config import Settings, get_settings

_WIND_RE = re.compile(r"\b(?P<dir>\d{3}|VRB)(?P<speed>\d{2,3})(?:G(?P<gust>\d{2,3}))?(?:KT|MPS)\b")
_VIS_RE = re.compile(r"\b(?P<vis>\d{4}|CAVOK|\d{1,2}SM|M?\d{1,2}/\d{1,2}SM)\b")
_TEMP_RE = re.compile(r"\b(?P<t>M?\d{2})/(?P<d>M?\d{2})\b")
_ALT_RE = re.compile(r"\b(?P<q>Q\d{4}|A\d{4})\b")
_CLOUD_RE = re.compile(r"\b(?P<cover>FEW|SCT|BKN|OVC|VV)(?P<height>\d{3})(?:CB|TCU)?\b")


@dataclass
class MetarData:
    station: str
    raw: str
    time: str = ""
    wind_dir: int | None = None
    wind_kt: int | None = None
    gust_kt: int | None = None
    visibility_sm: float | None = None
    clouds: list[tuple[str, int]] = field(default_factory=list)
    ceiling_ft: int | None = None
    temperature_c: int | None = None
    dewpoint_c: int | None = None
    altimeter_hpa: int | None = None
    flight_category: str = "UNKNOWN"
    cavok: bool = False

    def wind_text(self) -> str:
        if self.wind_kt is None:
            return "ветер неизвестен"
        direction = "переменный" if self.wind_dir is None else f"{self.wind_dir:03d}°"
        text = f"{direction} {self.wind_kt} узл."
        if self.gust_kt:
            text += f", порывы до {self.gust_kt} узл."
        return text

    def summary_ru(self) -> str:
        parts = [f"{self.station}: {self.wind_text()}"]
        if self.visibility_sm is not None:
            parts.append(f"видимость {self.visibility_sm:g} SM")
        if self.temperature_c is not None:
            parts.append(f"темп. {self.temperature_c}°C")
        if self.altimeter_hpa:
            parts.append(f"QNH {self.altimeter_hpa} гПа")
        parts.append(f"категория {self.flight_category}")
        return ", ".join(parts)


@dataclass
class TafData:
    station: str
    raw: str
    flight_category: str = "UNKNOWN"


def _temp(value: str) -> int:
    return -int(value[1:]) if value.startswith("M") else int(value)


def _parse_visibility(token: str) -> float | None:
    if token == "CAVOK":
        return 10.0
    if token.endswith("SM"):
        body = token[:-2]
        if "/" in body:
            num, den = body.split("/", 1)
            try:
                return round(float(num) / float(den), 2)
            except (ValueError, ZeroDivisionError):
                return None
        try:
            return float(body.replace("M", ""))
        except ValueError:
            return None
    if len(token) == 4 and token.isdigit():
        meters = int(token)
        if meters == 9999:
            return 10.0
        return round(meters / 1609.344, 2)
    return None


def parse_metar(raw: str) -> MetarData:
    text = " ".join((raw or "").upper().split())
    if not text:
        return MetarData(station="", raw="")
    tokens = text.split()
    station = ""
    for i, token in enumerate(tokens[:3]):
        if token in ("METAR", "SPECI"):
            continue
        if re.fullmatch(r"[A-Z0-9]{4}", token):
            station = token
            break
    data = MetarData(station=station, raw=text)

    for token in tokens:
        m = _WIND_RE.search(token)
        if m and data.wind_kt is None:
            if m.group("dir") != "VRB":
                data.wind_dir = int(m.group("dir"))
            data.wind_kt = int(m.group("speed"))
            if m.group("gust"):
                data.gust_kt = int(m.group("gust"))
            continue
        if data.visibility_sm is None:
            vm = _VIS_RE.search(token)
            if vm:
                vis = _parse_visibility(vm.group("vis"))
                if vis is not None:
                    data.visibility_sm = vis
                    data.cavok = vm.group("vis") == "CAVOK"
                    continue
        tm = _TEMP_RE.match(token)
        if tm and data.temperature_c is None:
            data.temperature_c = _temp(tm.group("t"))
            data.dewpoint_c = _temp(tm.group("d"))
            continue
        am = _ALT_RE.match(token)
        if am and data.altimeter_hpa is None:
            raw_alt = am.group("q")
            if raw_alt.startswith("Q"):
                data.altimeter_hpa = int(raw_alt[1:])
            else:
                data.altimeter_hpa = round((int(raw_alt[1:]) / 100.0) * 33.8639)
            continue

    for m in _CLOUD_RE.finditer(text):
        cover = m.group("cover")
        height_ft = int(m.group("height")) * 100
        data.clouds.append((cover, height_ft))
        if cover in ("BKN", "OVC", "VV"):
            data.ceiling_ft = height_ft if data.ceiling_ft is None else min(data.ceiling_ft, height_ft)

    data.flight_category = _flight_category(data.visibility_sm, data.ceiling_ft)
    return data


def _flight_category(visibility_sm: float | None, ceiling_ft: int | None) -> str:
    if visibility_sm is None and ceiling_ft is None:
        return "UNKNOWN"
    vis = 10.0 if visibility_sm is None else visibility_sm
    ceil = 99999 if ceiling_ft is None else ceiling_ft
    if vis < 1.0 or ceil < 500:
        return "LIFR"
    if vis < 3.0 or ceil < 1000:
        return "IFR"
    if vis <= 5.0 or ceil <= 3000:
        return "MVFR"
    return "VFR"


def parse_taf(raw: str) -> TafData:
    text = " ".join((raw or "").upper().split())
    tokens = text.split()
    station = ""
    for token in tokens[:3]:
        if re.fullmatch(r"[A-Z]{4}", token) and token not in ("TAF", "AMD", "COR"):
            station = token
            break
    return TafData(station=station, raw=text, flight_category=parse_metar(text.replace("TAF", "METAR", 1)).flight_category)


_cache: dict[str, tuple[float, Any]] = {}
CACHE_TTL = 300.0


def _http_get_json(url: str, timeout: int = 15) -> Any:
    req = urllib.request.Request(url, headers={"User-Agent": "flightplanner-bot/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as response:
        body = response.read().decode("utf-8", errors="replace")
    if not body.strip():
        return []
    return json.loads(body)


def _fetch_text(report_type: str, icao: str, base_url: str, timeout: int) -> str:
    query = urllib.parse.urlencode({"ids": icao.upper(), "format": "raw", "hours": 2})
    url = f"{base_url}/{report_type}?{query}"
    req = urllib.request.Request(url, headers={"User-Agent": "flightplanner-bot/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as response:
        return response.read().decode("utf-8", errors="replace").strip()


async def fetch_metar(icao: str, settings: Settings | None = None) -> MetarData | None:
    settings = settings or get_settings()
    key = f"metar:{icao.upper()}"
    cached = _cache.get(key)
    if cached and time.time() - cached[0] < CACHE_TTL:
        return parse_metar(cached[1])
    try:
        text = await asyncio.to_thread(
            _fetch_text, "metar", icao, settings.weather_base_url, settings.request_timeout
        )
    except Exception:
        return None
    if not text:
        return None
    _cache[key] = (time.time(), text)
    return parse_metar(text)


async def fetch_taf(icao: str, settings: Settings | None = None) -> TafData | None:
    settings = settings or get_settings()
    key = f"taf:{icao.upper()}"
    cached = _cache.get(key)
    if cached and time.time() - cached[0] < CACHE_TTL:
        return parse_taf(cached[1])
    try:
        text = await asyncio.to_thread(
            _fetch_text, "taf", icao, settings.weather_base_url, settings.request_timeout
        )
    except Exception:
        return None
    if not text:
        return None
    _cache[key] = (time.time(), text)
    return parse_taf(text)


def runway_wind_component(
    wind_dir: float | None,
    wind_kt: float,
    runway_heading: float,
    gust_kt: float | None = None,
) -> dict[str, float]:
    """Составляющие ветра для ВПП с курсом runway_heading (0..360)."""
    speed = float(wind_kt or 0)
    if wind_dir is None:
        return {"headwind": 0.0, "crosswind": speed, "gust_crosswind": float(gust_kt or speed)}
    angle = math_radians(wind_dir - runway_heading)
    import math

    headwind = speed * math.cos(angle)
    crosswind = abs(speed * math.sin(angle))
    gust = float(gust_kt or speed)
    return {
        "headwind": round(headwind, 1),
        "crosswind": round(crosswind, 1),
        "gust_crosswind": round(abs(gust * math.sin(angle)), 1),
    }


def math_radians(degrees: float) -> float:
    import math

    return math.radians(degrees)


def best_runway(
    wind_dir: float | None,
    wind_kt: float,
    runways: dict[str, float] | Sequence[tuple[str, float]],
    gust_kt: float | None = None,
) -> list[dict[str, Any]]:
    """Отсортировать ВПП по встречной составляющей (лучшая первой)."""
    items = list(runways.items()) if isinstance(runways, dict) else list(runways)
    result: list[dict[str, Any]] = []
    for ident, heading in items:
        comp = runway_wind_component(wind_dir, wind_kt, float(heading), gust_kt)
        result.append({"runway": ident, "heading": float(heading), **comp})
    result.sort(key=lambda r: (-r["headwind"], r["crosswind"]))
    return result
