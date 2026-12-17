"""Экспорт плана полёта в .pln (MSFS 2020/2024), .fms (X-Plane 11/12) и .lnm (Little Navmap)."""
from __future__ import annotations

import math
import re
import uuid
import xml.etree.ElementTree as ET
from typing import Any
from xml.dom import minidom

from .route import FlightPlan, Waypoint

SUPPORTED_FORMATS = ("pln", "fms", "lnm")


def _field(plan: Any, key: str, default: Any = "") -> Any:
    if isinstance(plan, dict):
        value = plan.get(key, default)
    else:
        value = getattr(plan, key, default)
    return default if value is None else value


def _airports(plan: FlightPlan) -> tuple[Any, Any]:
    from .airports import find_airport

    dep = find_airport(_field(plan, "departure"))
    arr = find_airport(_field(plan, "arrival"))
    return dep, arr


def _waypoints(plan: Any) -> list[Waypoint]:
    raw = _field(plan, "waypoints", [])
    result: list[Waypoint] = []
    for wp in raw or []:
        if isinstance(wp, Waypoint):
            result.append(wp)
        elif isinstance(wp, dict):
            result.append(
                Waypoint(
                    ident=str(wp.get("ident") or wp.get("name") or "WP"),
                    latitude=float(wp.get("latitude", wp.get("lat", 0))),
                    longitude=float(wp.get("longitude", wp.get("lon", 0))),
                    kind=str(wp.get("kind") or "waypoint"),
                )
            )
    if result:
        return result

    # Если список точек не передан, синтезируем начало и конец из известных аэропортов.
    from .airports import find_airport

    for code, kind in ((_field(plan, "departure"), "airport"), (_field(plan, "arrival"), "airport")):
        ap = find_airport(str(code))
        if ap:
            result.append(Waypoint(ap.ident, ap.latitude, ap.longitude, kind))
    return result


def _msfs_coord(lat: float, lon: float) -> str:
    ns = "N" if lat >= 0 else "S"
    ew = "E" if lon >= 0 else "W"
    alat = abs(lat)
    alon = abs(lon)
    lat_d = int(alat)
    lat_m = (alat - lat_d) * 60
    lon_d = int(alon)
    lon_m = (alon - lon_d) * 60
    return f"{ns}{lat_d:02d}° {lat_m:06.2f}',{ew}{lon_d:03d}° {lon_m:06.2f}'"


def to_msfs_pln(plan: Any) -> str:
    """Сформировать XML .pln для Microsoft Flight Simulator 2020/2024."""
    dep = str(_field(plan, "departure")).upper()
    arr = str(_field(plan, "arrival")).upper()
    altitude = int(float(_field(plan, "cruise_alt", 35000) or 35000))
    waypoints = _waypoints(plan)

    root = ET.Element("SimBase.Document", {"Type": "AceXML", "version": "1,0"})
    app = ET.SubElement(root, "AppVersion")
    ET.SubElement(app, "AppVersionMajor").text = "11"
    ET.SubElement(app, "AppVersionBuild").text = "282174"
    fp = ET.SubElement(root, "FlightPlan.FlightPlan")
    ET.SubElement(fp, "Title").text = f"{dep} to {arr}"
    ET.SubElement(fp, "FPType").text = "IFR"
    ET.SubElement(fp, "RouteType").text = "HighAlt"
    ET.SubElement(fp, "CruisingAlt").text = str(altitude)
    ET.SubElement(fp, "DepartureID").text = dep
    ET.SubElement(fp, "DeparturePosition").text = "1"
    ET.SubElement(fp, "DestinationID").text = arr
    ET.SubElement(fp, "DestinationPosition").text = "1"
    alternate = str(_field(plan, "alternate") or "")
    if alternate:
        ET.SubElement(fp, "AlternateID").text = alternate.upper()
        ET.SubElement(fp, "AlternatePosition").text = "1"
    ET.SubElement(fp, "DepartureName").text = dep
    ET.SubElement(fp, "DestinationName").text = arr
    ET.SubElement(fp, "CruiseSpeed").text = "450"

    for wp in waypoints:
        node = ET.SubElement(fp, "ATCWaypoint", {"id": wp.ident.upper()})
        ET.SubElement(node, "ATCWaypointType").text = (
            "Airport" if wp.kind == "airport" or wp.ident in (dep, arr) else "Intersection"
        )
        ET.SubElement(node, "WorldPosition").text = _msfs_coord(wp.latitude, wp.longitude) + ",+000000.00"
        ET.SubElement(node, "ICAOIdent").text = wp.ident.upper()

    rough = ET.tostring(root, encoding="utf-8")
    pretty = minidom.parseString(rough).toprettyxml(indent="  ", encoding="UTF-8").decode("utf-8")
    lines = [line for line in pretty.splitlines() if line.strip()]
    return "\n".join(lines) + "\n"


def to_xplane_fms(plan: Any) -> str:
    """Сформировать FMS v3 для X-Plane 11/12."""
    waypoints = _waypoints(plan)
    dep = str(_field(plan, "departure")).upper()
    arr = str(_field(plan, "arrival")).upper()
    if waypoints:
        first = waypoints[0]
        if first.ident.upper() != dep:
            from .airports import find_airport

            ap = find_airport(dep)
            if ap:
                waypoints.insert(0, Waypoint(ap.ident, ap.latitude, ap.longitude, "airport"))
        last = waypoints[-1]
        if last.ident.upper() != arr:
            from .airports import find_airport

            ap = find_airport(arr)
            if ap:
                waypoints.append(Waypoint(ap.ident, ap.latitude, ap.longitude, "airport"))

    lines = [
        "I",
        "3 1100",
        f"1 {uuid.uuid5(uuid.NAMESPACE_URL, dep + '-' + arr + '-' + str(_field(plan, 'created_at', '')))}",
        f"2 {len(waypoints)}",
    ]
    for i, wp in enumerate(waypoints):
        # Тип 1 — аэропорт, 11 — точка; X-Plane корректно импортирует оба.
        kind = 1 if wp.kind == "airport" or i in (0, len(waypoints) - 1) else 11
        if wp.kind == "airport" and i in (0, len(waypoints) - 1):
            lines.append(f"3 {wp.ident.upper()} {wp.latitude:.6f} {wp.longitude:.6f}")
        else:
            lines.append(f"{kind} {wp.ident.upper()} {wp.latitude:.6f} {wp.longitude:.6f}")
    return "\n".join(lines) + "\n"


def to_lnm(plan: Any) -> str:
    """Сформировать XML .lnm для Little Navmap."""
    dep = str(_field(plan, "departure")).upper()
    arr = str(_field(plan, "arrival")).upper()
    root = ET.Element(
        "FlightPlan",
        {"xmlns": "http://www.littlenavmap.org/flightplan", "version": "1.0"},
    )
    ET.SubElement(root, "DepartureIdent").text = dep
    ET.SubElement(root, "DestinationIdent").text = arr
    alt = str(_field(plan, "alternate") or "")
    if alt:
        ET.SubElement(root, "AlternateIdent").text = alt.upper()
    ET.SubElement(root, "CruisingAlt").text = str(int(float(_field(plan, "cruise_alt", 35000) or 35000)))
    ET.SubElement(root, "Route").text = str(_field(plan, "route_string", "DCT"))

    for wp in _waypoints(plan):
        node = ET.SubElement(root, "FlightPlanWaypoint")
        ET.SubElement(node, "Type").text = "Airport" if wp.kind == "airport" else "Waypoint"
        ET.SubElement(node, "Ident").text = wp.ident.upper()
        ET.SubElement(node, "Name").text = wp.ident.upper()
        ET.SubElement(node, "Lat").text = f"{wp.latitude:.6f}"
        ET.SubElement(node, "Lon").text = f"{wp.longitude:.6f}"
        ET.SubElement(node, "Alt").text = "0"

    rough = ET.tostring(root, encoding="utf-8")
    pretty = minidom.parseString(rough).toprettyxml(indent="  ", encoding="UTF-8").decode("utf-8")
    lines = [line for line in pretty.splitlines() if line.strip()]
    return "\n".join(lines) + "\n"


def export_text(plan: Any, fmt: str) -> str:
    fmt = (fmt or "").lower().lstrip(".")
    if fmt == "pln":
        return to_msfs_pln(plan)
    if fmt == "fms":
        return to_xplane_fms(plan)
    if fmt == "lnm":
        return to_lnm(plan)
    raise ValueError(f"Неизвестный формат экспорта: {fmt}. Доступны: {', '.join(SUPPORTED_FORMATS)}")


def export_bytes(plan: Any, fmt: str) -> bytes:
    return export_text(plan, fmt).encode("utf-8")


def export_filename(plan: Any, fmt: str) -> str:
    dep = re.sub(r"[^A-Za-z0-9]", "", str(_field(plan, "departure", "DEP")).upper()) or "DEP"
    arr = re.sub(r"[^A-Za-z0-9]", "", str(_field(plan, "arrival", "ARR")).upper()) or "ARR"
    ext = (fmt or "pln").lower().lstrip(".")
    if ext not in SUPPORTED_FORMATS:
        ext = "pln"
    return f"{dep}-{arr}.{ext}"
