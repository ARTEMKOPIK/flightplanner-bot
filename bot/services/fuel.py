"""Упрощённый расчёт топлива, загрузки и коммерческой нагрузки."""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class AircraftProfile:
    code: str
    name: str
    cruise_kts: float
    burn_kg_per_hour: float
    taxi_kg_per_min: float
    oew_kg: float
    mtow_kg: float
    mlw_kg: float
    max_fuel_kg: float
    seats: int
    default_alt: int = 35000


PROFILES: dict[str, AircraftProfile] = {
    "A320": AircraftProfile("A320", "Airbus A320-200", 447, 2400, 12, 42600, 78000, 66000, 24200, 180, 35000),
    "A321": AircraftProfile("A321", "Airbus A321-200", 450, 2700, 13, 48500, 93500, 77800, 24200, 220, 35000),
    "B738": AircraftProfile("B738", "Boeing 737-800", 453, 2500, 12, 41400, 79015, 66360, 20894, 189, 37000),
    "B77W": AircraftProfile("B77W", "Boeing 777-300ER", 490, 7500, 28, 167800, 351500, 251290, 145500, 368, 39000),
    "A359": AircraftProfile("A359", "Airbus A350-900", 488, 5800, 22, 142000, 280000, 207000, 110000, 325, 39000),
    "CRJ9": AircraftProfile("CRJ9", "Bombardier CRJ-900", 447, 1500, 8, 21430, 38330, 34019, 8820, 90, 37000),
    "AT76": AircraftProfile("AT76", "ATR 72-600", 270, 650, 5, 13900, 23000, 22350, 5000, 72, 20000),
    "C172": AircraftProfile("C172", "Cessna 172S", 122, 35, 1.5, 767, 1157, 1157, 200, 3, 8000),
}
DEFAULT_AIRCRAFT = "A320"
KG_TO_LB = 2.2046226218


@dataclass
class FuelInput:
    distance_nm: float
    aircraft: str = DEFAULT_AIRCRAFT
    passengers: int | None = None
    baggage_per_pax_kg: float = 23.0
    pax_weight_kg: float = 85.0
    cruise_kts: float | None = None
    cruise_alt: int | None = None
    taxi_min: int = 15
    alternate_nm: float = 0.0
    contingency_pct: float = 5.0
    reserve_min: int = 30
    holding_min: int = 0
    extra_fuel_kg: float = 0.0


@dataclass
class FuelResult:
    aircraft: str
    aircraft_name: str
    distance_nm: float
    passengers: int
    seats: int
    payload_kg: float
    oew_kg: float
    zfw_kg: float
    tow_kg: float
    landing_weight_kg: float
    taxi_fuel_kg: float
    trip_fuel_kg: float
    contingency_fuel_kg: float
    reserve_fuel_kg: float
    alternate_fuel_kg: float
    holding_fuel_kg: float
    extra_fuel_kg: float
    block_fuel_kg: float
    landing_fuel_kg: float
    ete_min: int
    cruise_kts: float
    cruise_alt: int
    warnings: list[str] = field(default_factory=list)

    @property
    def fuel_kg(self) -> float:
        return self.block_fuel_kg

    def as_dict(self) -> dict:
        return self.__dict__.copy()


def get_profile(aircraft: str) -> AircraftProfile:
    key = (aircraft or DEFAULT_AIRCRAFT).upper().replace("-", "")
    aliases = {"B737": "B738", "738": "B738", "320": "A320", "A20N": "A320", "A21N": "A321", "777": "B77W", "350": "A359", "CRJ": "CRJ9", "ATR": "AT76"}
    key = aliases.get(key, key)
    if key not in PROFILES:
        raise ValueError(f"Неизвестный тип ВС: {aircraft}. Доступны: {', '.join(PROFILES)}")
    return PROFILES[key]


def parse_aircraft(value: str) -> AircraftProfile | None:
    try:
        return get_profile(value)
    except ValueError:
        return None


def calculate_fuel(data: FuelInput | None = None, **kwargs) -> FuelResult:
    if data is None:
        data = FuelInput(**kwargs)
    profile = get_profile(data.aircraft)
    passengers = profile.seats * 0.8 if data.passengers is None else int(data.passengers)
    if passengers < 0:
        raise ValueError("Число пассажиров не может быть отрицательным")
    if data.distance_nm < 0:
        raise ValueError("Дистанция не может быть отрицательной")

    cruise_kts = float(data.cruise_kts or profile.cruise_kts)
    cruise_alt = int(data.cruise_alt or profile.default_alt)
    ete_min = int(round((float(data.distance_nm) / max(cruise_kts, 1.0)) * 60))

    taxi = profile.taxi_kg_per_min * max(0, data.taxi_min)
    trip = profile.burn_kg_per_hour * ete_min / 60.0
    contingency = trip * max(0.0, data.contingency_pct) / 100.0
    reserve = profile.burn_kg_per_hour * max(0, data.reserve_min) / 60.0
    holding = profile.burn_kg_per_hour * max(0, data.holding_min) / 60.0
    alternate = profile.burn_kg_per_hour * (
        (data.alternate_nm / max(cruise_kts, 1.0)) * 60.0
    ) / 60.0 + profile.taxi_kg_per_min * 5
    extra = max(0.0, float(data.extra_fuel_kg))
    block = taxi + trip + contingency + reserve + holding + alternate + extra
    landing_fuel = block - taxi - trip
    if landing_fuel < reserve + alternate:
        landing_fuel = reserve + alternate

    payload = passengers * (data.pax_weight_kg + data.baggage_per_pax_kg)
    zfw = profile.oew_kg + payload
    tow = zfw + block - taxi
    landing_weight = zfw + landing_fuel

    warnings: list[str] = []
    if passengers > profile.seats:
        warnings.append(f"Пассажиров {passengers} больше, чем мест ({profile.seats})")
    if block > profile.max_fuel_kg:
        warnings.append(f"Топливо {block:.0f} кг превышает максимум {profile.max_fuel_kg:.0f} кг")
    if tow > profile.mtow_kg:
        warnings.append(f"Взлётная масса {tow:.0f} кг превышает MTOW {profile.mtow_kg:.0f} кг")
    if landing_weight > profile.mlw_kg:
        warnings.append(f"Посадочная масса {landing_weight:.0f} кг превышает MLW {profile.mlw_kg:.0f} кг")

    return FuelResult(
        aircraft=profile.code,
        aircraft_name=profile.name,
        distance_nm=round(float(data.distance_nm), 1),
        passengers=passengers,
        seats=profile.seats,
        payload_kg=round(payload, 0),
        oew_kg=round(profile.oew_kg, 0),
        zfw_kg=round(zfw, 0),
        tow_kg=round(tow, 0),
        landing_weight_kg=round(landing_weight, 0),
        taxi_fuel_kg=round(taxi, 0),
        trip_fuel_kg=round(trip, 0),
        contingency_fuel_kg=round(contingency, 0),
        reserve_fuel_kg=round(reserve, 0),
        alternate_fuel_kg=round(alternate, 0),
        holding_fuel_kg=round(holding, 0),
        extra_fuel_kg=round(extra, 0),
        block_fuel_kg=round(block, 0),
        landing_fuel_kg=round(landing_fuel, 0),
        ete_min=ete_min,
        cruise_kts=cruise_kts,
        cruise_alt=cruise_alt,
        warnings=warnings,
    )


def kg_to_lb(kg: float) -> float:
    return round(float(kg) * KG_TO_LB, 0)
