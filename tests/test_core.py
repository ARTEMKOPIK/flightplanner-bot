"""Офлайн-тесты ядра: маршрут, топливо, погода, экспорт, SimBrief, база данных."""
from __future__ import annotations

import asyncio
import math
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from bot.config import get_settings, reset_settings_cache
from bot.db import Database
from bot.services.airports import AirportIndex, find_airport, haversine_nm, search_airports
from bot.services.export import export_bytes, export_filename, export_text
from bot.services.fuel import FuelInput, PROFILES, calculate_fuel, get_profile, kg_to_lb
from bot.services.route import FlightPlan, build_route, format_duration, point_in_polygon
from bot.services.simbrief import SimBriefError, parse_ofp
from bot.services.weather import best_runway, parse_metar, runway_wind_component


def test_airports_lookup_and_search():
    uuee = find_airport("UUEE")
    assert uuee is not None
    assert uuee.ident == "UUEE"
    assert find_airport("SVO").ident == "UUEE"
    assert find_airport(" uuee ").ident == "UUEE"
    assert find_airport("ZZZZ") is None
    results = search_airports("Moscow", limit=5)
    assert results and results[0].country == "RU"
    assert any(ap.ident == "UUEE" for ap in results)


def test_haversine_known_distance():
    # Москва (UUEE) — Лондон (EGLL): около 1400 морских миль
    dist = haversine_nm(55.9726, 37.4146, 51.4706, -0.4619)
    assert 1300 < dist < 1500
    assert haversine_nm(55.9726, 37.4146, 55.9726, 37.4146) == 0


def test_build_route_great_circle():
    dep = find_airport("UUEE")
    arr = find_airport("EGLL")
    plan = build_route(dep, arr, aircraft="A320", callsign="FP101", cruise_alt=35000)
    assert plan.departure == "UUEE" and plan.arrival == "EGLL"
    assert plan.waypoints[0].ident == "UUEE"
    assert plan.waypoints[-1].ident == "EGLL"
    assert plan.distance_nm > 1000
    assert plan.ete_min > 120
    assert plan.route_string.startswith("DCT")
    assert plan.cruise_alt == 35000
    # Промежуточные точки находятся между аэродромами
    for wp in plan.waypoints[1:-1]:
        assert 50 < wp.latitude < 57
        assert 0 < wp.longitude < 38


def test_build_route_custom_waypoints_and_avoid():
    dep = find_airport("UUEE")
    arr = find_airport("EGLL")
    plan = build_route(
        dep,
        arr,
        [("BIG", 51.33, 0.03), ("ABD", 50.0, 30.0)],
        sid="IDOR2A",
        star="LOGAN2H",
    )
    assert [w.ident for w in plan.waypoints] == ["UUEE", "BIG", "ABD", "EGLL"]
    assert "IDOR2A" in plan.route_string and "LOGAN2H" in plan.route_string
    assert "BIG ABD" in plan.route_string
    # Полигон вокруг середины маршрута должен смещать автоматические точки
    poly = [(54.0, 20.0), (56.0, 20.0), (56.0, 30.0), (54.0, 30.0)]
    assert point_in_polygon(55.0, 25.0, poly)
    avoided = build_route(dep, arr, avoid_polygons=[poly])
    for wp in avoided.waypoints[1:-1]:
        assert not point_in_polygon(wp.latitude, wp.longitude, poly)


def test_flight_plan_dict_roundtrip():
    dep, arr = find_airport("UUEE"), find_airport("EGLL")
    plan = build_route(dep, arr, aircraft="B738", passengers=160, fuel_kg=9000)
    restored = FlightPlan.from_dict(plan.to_dict())
    assert restored.departure == plan.departure
    assert restored.waypoints[0].ident == "UUEE"
    assert restored.waypoints[-1].ident == "EGLL"
    assert restored.fuel_kg == 9000
    assert format_duration(135) == "2 ч 15 мин"


def test_fuel_calculation_and_limits():
    result = calculate_fuel(
        FuelInput(distance_nm=1400, aircraft="A320", passengers=150, alternate_nm=100)
    )
    assert result.aircraft == "A320"
    assert result.passengers == 150
    assert result.block_fuel_kg > result.trip_fuel_kg > 0
    assert result.reserve_fuel_kg > 0
    assert result.alternate_fuel_kg > 0
    assert result.taxi_fuel_kg > 0
    assert result.ete_min > 120
    assert result.payload_kg == 150 * (85 + 23)
    assert result.tow_kg > result.zfw_kg
    assert result.landing_weight_kg > result.zfw_kg
    assert result.warnings == []

    overloaded = calculate_fuel(FuelInput(distance_nm=5000, aircraft="C172", passengers=2))
    assert overloaded.warnings  # превышение массы/топлива
    assert kg_to_lb(1000) == 2205


def test_fuel_aircraft_validation():
    assert get_profile("B738").name.startswith("Boeing")
    assert get_profile("A20N").code == "A320"
    assert "C172" in PROFILES
    try:
        get_profile("UNKNOWN")
        assert False, "должно быть исключение"
    except ValueError:
        pass


def test_metar_parsing_and_categories():
    m = parse_metar("EGLL 171250Z 27012G22KT 9999 SCT025 BKN040 12/07 Q1013")
    assert m.station == "EGLL"
    assert m.wind_dir == 270 and m.wind_kt == 12 and m.gust_kt == 22
    assert m.visibility_sm == 10.0
    assert m.ceiling_ft == 4000
    assert m.temperature_c == 12 and m.dewpoint_c == 7
    assert m.altimeter_hpa == 1013
    assert m.flight_category == "VFR"

    ifr = parse_metar("KJFK 171251Z 05012KT 2SM BKN008 OVC015 05/04 A2992")
    assert ifr.visibility_sm == 2.0
    assert ifr.ceiling_ft == 800
    assert ifr.altimeter_hpa == 1013
    assert ifr.flight_category == "IFR"

    lifr = parse_metar("UUEE 171200Z VRB03KT 0400 FG VV002 M05/M06 Q1015")
    assert lifr.wind_dir is None and lifr.wind_kt == 3
    assert lifr.temperature_c == -5 and lifr.dewpoint_c == -6
    assert lifr.flight_category == "LIFR"

    cavok = parse_metar("UUEE 171200Z 24005KT CAVOK 20/10 Q1020")
    assert cavok.visibility_sm == 10.0
    assert cavok.flight_category == "VFR"

    empty = parse_metar("")
    assert empty.flight_category == "UNKNOWN"


def test_runway_wind_and_best_runway():
    comp = runway_wind_component(270, 20, 270)
    assert math.isclose(comp["headwind"], 20.0, abs_tol=0.1)
    assert math.isclose(comp["crosswind"], 0.0, abs_tol=0.1)
    cross = runway_wind_component(270, 20, 180)
    assert math.isclose(cross["headwind"], 0.0, abs_tol=0.1)
    assert math.isclose(cross["crosswind"], 20.0, abs_tol=0.1)
    best = best_runway(270, 20, {"09": 90, "27": 270}, gust_kt=30)
    assert best[0]["runway"] == "27"
    assert best[0]["headwind"] == 20.0
    assert best[0]["gust_crosswind"] == 0.0
    assert best[1]["headwind"] == -20.0


def test_export_formats():
    dep, arr = find_airport("UUEE"), find_airport("EGLL")
    plan = build_route(dep, arr, aircraft="A320", cruise_alt=35000)
    plan.fuel_kg = 9500

    pln = export_text(plan, "pln")
    root = ET.fromstring(pln)
    assert root.tag == "SimBase.Document"
    assert root.findtext(".//DepartureID") == "UUEE"
    assert root.findtext(".//DestinationID") == "EGLL"
    wps = root.findall(".//ATCWaypoint")
    assert wps[0].attrib["id"] == "UUEE"
    assert wps[-1].attrib["id"] == "EGLL"
    assert "N55°" in root.findtext(".//WorldPosition")

    fms = export_text(plan, "fms")
    lines = fms.strip().splitlines()
    assert lines[0] == "I"
    assert lines[1].startswith("3 ")
    assert lines[2].startswith("1 ")
    assert lines[3].startswith("2 ")
    assert any("UUEE" in line for line in lines)
    assert any("EGLL" in line for line in lines)
    assert fms.endswith("\n")

    lnm = export_text(plan, "lnm")
    lnm_root = ET.fromstring(lnm)
    assert lnm_root.tag.endswith("FlightPlan")
    ns = "{http://www.littlenavmap.org/flightplan}"
    assert lnm_root.findtext(f"{ns}DepartureIdent") == "UUEE"
    assert len(lnm_root.findall(f"{ns}FlightPlanWaypoint")) == len(plan.waypoints)

    for fmt in ("pln", "fms", "lnm"):
        assert export_filename(plan, fmt) == f"UUEE-EGLL.{fmt}"
        assert isinstance(export_bytes(plan, fmt), bytes)
    try:
        export_text(plan, "xyz")
        assert False
    except ValueError:
        pass


def test_simbrief_parse_ofp():
    sample = {
        "fetch": {"status": "Success"},
        "origin": {"icao_code": "UUEE", "name": "Sheremetyevo", "lat": 55.9726, "lon": 37.4146},
        "destination": {"icao_code": "EGLL", "name": "Heathrow", "lat": 51.4706, "lon": -0.4619},
        "alternate": {"icao_code": "EGKK", "name": "Gatwick", "lat": 51.1481, "lon": -0.1903},
        "general": {
            "route": "IDOR2A DCT BIG DCT LOGAN2H",
            "distance": "1400",
            "initial_altitude": "35000",
            "aircraft_icao": "A320",
            "sid_ident": "IDOR2A",
            "star_ident": "LOGAN2H",
        },
        "atc": {"callsign": "AFL123"},
        "fuel": {"plan_ramp": "9500", "taxi": "200", "enroute_burn": "7500"},
        "weights": {"pax_count": "150", "payload": "16200", "zero_fuel_weight": "58800", "est_tow": "68100"},
        "times": {"est_time_enroute": "7200"},
        "navlog": {
            "fix": [
                {"ident": "UUEE", "pos_lat": "55.9726", "pos_long": "37.4146"},
                {"ident": "BIG", "pos_lat": "51.33", "pos_long": "0.03"},
                {"ident": "EGLL", "pos_lat": "51.4706", "pos_long": "-0.4619"},
            ]
        },
    }
    plan = parse_ofp(sample)
    assert plan.source == "simbrief"
    assert plan.departure == "UUEE" and plan.arrival == "EGLL"
    assert plan.alternate == "EGKK"
    assert plan.route_string == "IDOR2A DCT BIG DCT LOGAN2H"
    assert plan.sid == "IDOR2A" and plan.star == "LOGAN2H"
    assert plan.fuel_kg == 9500
    assert plan.passengers == 150
    assert plan.callsign == "AFL123"
    assert plan.ete_min == 120
    assert [w.ident for w in plan.waypoints] == ["UUEE", "BIG", "EGLL"]

    try:
        parse_ofp({"fetch": {"status": "Error", "message": "bad"}, "origin": {}, "destination": {}})
        assert False
    except SimBriefError:
        pass
    try:
        parse_ofp({"fetch": {"status": "Success"}})
        assert False
    except SimBriefError:
        pass


def test_database_roundtrip(tmp_path):
    async def scenario():
        db = Database(tmp_path / "plans.sqlite3")
        await db.init()
        await db.upsert_user(42, "pilot", "Ivan")
        plan = {
            "callsign": "FP123",
            "departure": "UUEE",
            "arrival": "EGLL",
            "alternate": "EGKK",
            "aircraft": "A320",
            "distance_nm": 1400.5,
            "ete_min": 210,
            "fuel_kg": 9500,
            "passengers": 150,
            "route_string": "DCT",
            "waypoints": [{"ident": "UUEE", "latitude": 55.97, "longitude": 37.41, "kind": "airport"}],
        }
        plan_id = await db.save_plan(42, plan)
        assert plan_id == 1
        plans = await db.list_plans(42)
        assert len(plans) == 1
        loaded = await db.get_plan(42, plan_id)
        assert loaded["departure"] == "UUEE" and loaded["fuel_kg"] == 9500.0
        assert loaded["waypoints"][0]["ident"] == "UUEE"
        assert await db.get_plan(999, plan_id) is None
        assert await db.delete_plan(42, plan_id) is True
        assert await db.list_plans(42) == []
        assert await db.delete_plan(42, plan_id) is False

    asyncio.run(scenario())


def test_config_from_env(monkeypatch):
    monkeypatch.setenv("BOT_TOKEN", "token-123")
    monkeypatch.setenv("SIMBRIEF_USERNAME", "pilot1")
    monkeypatch.setenv("REQUEST_TIMEOUT", "25")
    reset_settings_cache()
    s = get_settings()
    assert s.bot_token == "token-123"
    assert s.simbrief_configured
    assert s.request_timeout == 25
    reset_settings_cache()
