"""Хендлеры Telegram-бота: планирование, погода, история и экспорт файлов."""
from __future__ import annotations

import random
from typing import Any

from aiogram import F, Router
from aiogram.enums import ParseMode
from aiogram.filters import Command, CommandObject
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    BufferedInputFile,
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)

from ..config import get_settings
from ..db import Database
from ..services.airports import find_airport, search_airports
from ..services.export import export_bytes, export_filename
from ..services.fuel import FuelInput, PROFILES, calculate_fuel, get_profile
from ..services.route import FlightPlan, build_route, format_duration
from ..services.simbrief import SimBriefError, fetch_flightplan
from ..services.weather import best_runway, fetch_metar, fetch_taf

router = Router()
settings = get_settings()
db = Database(settings.db_path)


class PlanForm(StatesGroup):
    departure = State()
    arrival = State()
    aircraft = State()
    cruise = State()
    passengers = State()
    weather = State()


def _kb(rows: list[list[tuple[str, str]]]) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=text, callback_data=data) for text, data in row]
            for row in rows
        ]
    )


def _main_kb() -> InlineKeyboardMarkup:
    return _kb(
        [
            [("✈️ Создать план", "plan:new")],
            [("🌤 Погода METAR/TAF", "weather:ask"), ("🗂 История", "history:show")],
            [("ℹ️ Помощь", "help:show")],
        ]
    )


def _aircraft_kb() -> InlineKeyboardMarkup:
    codes = list(PROFILES)
    rows: list[list[tuple[str, str]]] = []
    for i in range(0, len(codes), 2):
        rows.append([(f"{c} — {PROFILES[c].name}", f"ac:{c}") for c in codes[i : i + 2]])
    rows.append([("❌ Отмена", "plan:cancel")])
    return _kb(rows)


def _altitude_kb(default_alt: int) -> InlineKeyboardMarkup:
    values = sorted({20000, 30000, 35000, 37000, 39000, default_alt})
    rows = [[(f"{v} ft", f"alt:{v}") for v in values[i : i + 3]] for i in range(0, len(values), 3)]
    rows.append([("❌ Отмена", "plan:cancel")])
    return _kb(rows)


def _pax_kb(default_pax: int) -> InlineKeyboardMarkup:
    return _kb(
        [
            [(f"👥 {default_pax} пассажиров (80%)", f"pax:{default_pax}")],
            [("❌ Отмена", "plan:cancel")],
        ]
    )


def _confirm_kb() -> InlineKeyboardMarkup:
    return _kb(
        [
            [("✅ Рассчитать и сохранить", "plan:confirm")],
            [("🔄 Начать заново", "plan:new"), ("❌ Отмена", "plan:cancel")],
        ]
    )


def _export_kb(plan_id: int) -> InlineKeyboardMarkup:
    return _kb(
        [
            [("MSFS .pln", f"exp:pln:{plan_id}"), ("X-Plane .fms", f"exp:fms:{plan_id}")],
            [("Little Navmap .lnm", f"exp:lnm:{plan_id}")],
            [("✈️ Новый план", "plan:new"), ("🗂 История", "history:show")],
        ]
    )


def _summary(data: dict[str, Any]) -> str:
    aircraft = str(data.get("aircraft") or "—")
    profile = PROFILES.get(aircraft)
    name = profile.name if profile else aircraft
    lines = [
        "📋 Маршрут",
        f"Вылет: {data.get('departure', '—')}",
        f"Прилёт: {data.get('arrival', '—')}",
        f"ВС: {aircraft} — {name}",
        f"Эшелон: {int(data.get('cruise_alt', 35000)):,} ft".replace(",", " "),
        f"Пассажиры: {data.get('passengers', '—')}",
    ]
    if data.get("distance_nm"):
        lines.append(f"Дистанция: {float(data['distance_nm']):.0f} NM")
    if data.get("ete_min"):
        lines.append(f"Время в пути: {format_duration(int(data['ete_min']))}")
    if data.get("route_string"):
        lines.append(f"Маршрут: {data['route_string']}")
    return "\n".join(lines)


def _saved_summary(plan: dict[str, Any]) -> str:
    lines = [_summary(plan)]
    if plan.get("fuel_kg"):
        lines.append(f"Топливо (block): {float(plan['fuel_kg']):.0f} кг")
    if plan.get("payload_kg"):
        lines.append(f"Коммерческая загрузка: {float(plan['payload_kg']):.0f} кг")
    if plan.get("zfw_kg"):
        lines.append(f"ZFW: {float(plan['zfw_kg']):.0f} кг")
    if plan.get("tow_kg"):
        lines.append(f"TOW: {float(plan['tow_kg']):.0f} кг")
    lines.append(f"Источник: {'SimBrief' if plan.get('source') == 'simbrief' else 'локальный расчёт'}")
    if plan.get("simbrief_note"):
        lines.append(str(plan["simbrief_note"]))
    return "\n".join(lines)


async def _reply(event: Message | CallbackQuery, text: str, markup: InlineKeyboardMarkup | None = None) -> None:
    if isinstance(event, CallbackQuery):
        await event.answer()
        target = event.message
        if target is None:
            return
        try:
            await target.answer(text, reply_markup=markup)
        except Exception:
            pass
        return
    await event.answer(text, reply_markup=markup)


@router.message(Command("start"))
async def cmd_start(message: Message, state: FSMContext) -> None:
    await state.clear()
    user = message.from_user
    if user and message.chat:
        await db.upsert_user(message.chat.id, user.username or "", user.first_name or "")
    await message.answer(
        "✈️ Привет! Я планировщик полётов для MSFS 2020/2024 и X-Plane 11/12.\n\n"
        "Соберу маршрут, посчитаю топливо и загрузку, покажу METAR/TAF и отдам готовый файл "
        ".pln, .fms или .lnm.\n\nВыберите действие:",
        reply_markup=_main_kb(),
    )


@router.message(Command("help"))
async def cmd_help(message: Message) -> None:
    await message.answer(
        "Команды:\n"
        "/plan — создать план полёта\n"
        "/weather ICAO — METAR/TAF и ветер по ВПП\n"
        "/history — последние планы\n"
        "/simbrief DEP ARR — получить план из SimBrief\n"
        "/help — эта справка\n\n"
        "Всё остальное — inline-кнопками. Нажмите «Создать план» и последовательно "
        "укажите аэродром вылета, прилёта, тип ВС, эшелон и число пассажиров.",
    )


@router.message(Command("plan"))
async def cmd_plan(message: Message, state: FSMContext) -> None:
    await _start_plan(message, state)


@router.callback_query(F.data == "help:show")
async def cb_help(callback: CallbackQuery) -> None:
    await _reply(
        callback,
        "Как пользоваться:\n"
        "1. Нажмите «Создать план».\n"
        "2. Введите ICAO или IATA аэродрома вылета и прилёта.\n"
        "3. Выберите самолёт, эшелон и число пассажиров.\n"
        "4. Подтвердите расчёт и скачайте .pln (MSFS), .fms (X-Plane) или .lnm (Little Navmap).\n\n"
        "Погода берётся с aviationweather.gov, маршрут — по ортодромии или из SimBrief.",
        _main_kb(),
    )


async def _start_plan(event: Message | CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    await state.set_state(PlanForm.departure)
    await _reply(
        event,
        "🛫 Введите код аэродрома вылета (ICAO или IATA), например UUEE или SVO:",
        _kb([[("❌ Отмена", "plan:cancel")]]),
    )


@router.callback_query(F.data == "plan:new")
async def cb_new(callback: CallbackQuery, state: FSMContext) -> None:
    await _start_plan(callback, state)


@router.callback_query(F.data == "plan:cancel")
async def cb_cancel(callback: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    await _reply(callback, "Отменено. Выберите действие:", _main_kb())


@router.message(PlanForm.departure)
async def on_departure(message: Message, state: FSMContext) -> None:
    code = (message.text or "").strip()
    airport = find_airport(code, settings.airports_csv)
    if not airport:
        suggestions = search_airports(code, 5, settings.airports_csv)
        hint = ""
        if suggestions:
            hint = "\nВозможно, вы имели в виду: " + ", ".join(
                f"{a.ident} ({a.municipality or a.name})" for a in suggestions
            )
        await message.answer(
            f"Аэродром «{code}» не найден.{hint}\nВведите ICAO/IATA ещё раз:", reply_markup=_kb([[("❌ Отмена", "plan:cancel")]])
        )
        return
    await state.update_data(departure=airport.ident)
    await state.set_state(PlanForm.arrival)
    await message.answer(
        f"Вылет: {airport.ident} — {airport.name}.\n🛬 Теперь введите аэродром прилёта (ICAO или IATA):",
        reply_markup=_kb([[("❌ Отмена", "plan:cancel")]]),
    )


@router.message(PlanForm.arrival)
async def on_arrival(message: Message, state: FSMContext) -> None:
    code = (message.text or "").strip()
    airport = find_airport(code, settings.airports_csv)
    data = await state.get_data()
    if not airport:
        suggestions = search_airports(code, 5, settings.airports_csv)
        hint = ""
        if suggestions:
            hint = "\nВозможно, вы имели в виду: " + ", ".join(
                f"{a.ident} ({a.municipality or a.name})" for a in suggestions
            )
        await message.answer(
            f"Аэродром «{code}» не найден.{hint}\nВведите ICAO/IATA ещё раз:",
            reply_markup=_kb([[("❌ Отмена", "plan:cancel")]]),
        )
        return
    if airport.ident == data.get("departure"):
        await message.answer("Вылет и прилёт совпадают. Укажите другой аэродром прилёта:")
        return
    await state.update_data(arrival=airport.ident)
    await state.set_state(PlanForm.aircraft)
    await message.answer(
        f"Вылет {data['departure']} → прилёт {airport.ident} — {airport.name}.\n"
        "🛩 Выберите тип воздушного судна (или введите код, например B738):",
        reply_markup=_aircraft_kb(),
    )


def _aircraft_prompt(profile_code: str, default_alt: int) -> str:
    profile = PROFILES[profile_code]
    return (
        f"ВС: {profile.code} — {profile.name}.\n"
        f"Крейсерская скорость ~{profile.cruise_kts:.0f} узл., рекомендованный эшелон {default_alt} ft.\n"
        "Выберите эшелон полёта:"
    )


@router.callback_query(F.data.startswith("ac:"))
async def cb_aircraft(callback: CallbackQuery, state: FSMContext) -> None:
    code = (callback.data or "").split(":", 1)[1].upper()
    if code not in PROFILES:
        await _reply(callback, "Неизвестный тип ВС. Выберите из списка:", _aircraft_kb())
        return
    await state.update_data(aircraft=code)
    await state.set_state(PlanForm.cruise)
    profile = get_profile(code)
    await _reply(callback, _aircraft_prompt(code, profile.default_alt), _altitude_kb(profile.default_alt))


@router.message(PlanForm.aircraft)
async def on_aircraft_text(message: Message, state: FSMContext) -> None:
    from ..services.fuel import parse_aircraft

    profile = parse_aircraft((message.text or "").strip())
    if not profile:
        await message.answer(
            f"Тип ВС не распознан. Доступны: {', '.join(PROFILES)}.\nВыберите кнопкой или введите код:",
            reply_markup=_aircraft_kb(),
        )
        return
    await state.update_data(aircraft=profile.code)
    await state.set_state(PlanForm.cruise)
    await message.answer(
        _aircraft_prompt(profile.code, profile.default_alt),
        reply_markup=_altitude_kb(profile.default_alt),
    )


@router.callback_query(F.data.startswith("alt:"))
async def cb_altitude(callback: CallbackQuery, state: FSMContext) -> None:
    raw = (callback.data or "").split(":", 1)[1]
    data = await state.get_data()
    profile = get_profile(str(data.get("aircraft") or "A320"))
    altitude = profile.default_alt if raw == "default" else int(raw)
    altitude = max(5000, min(altitude, 45000))
    await state.update_data(cruise_alt=altitude)
    await state.set_state(PlanForm.passengers)
    default_pax = expected_pax(profile.seats)
    await _reply(
        callback,
        f"Эшелон: {altitude:,} ft.\n👥 Введите число пассажиров (0–{profile.seats}) "
        f"или нажмите кнопку для {default_pax}:".replace(",", " "),
        _pax_kb(default_pax),
    )


def expected_pax(seats: int) -> int:
    return max(1, int(seats * 0.8))


@router.callback_query(F.data.startswith("pax:"))
async def cb_pax(callback: CallbackQuery, state: FSMContext) -> None:
    raw = (callback.data or "").split(":", 1)[1]
    data = await state.get_data()
    profile = get_profile(str(data.get("aircraft") or "A320"))
    if raw == "default":
        pax = expected_pax(profile.seats)
    else:
        pax = int(raw)
    if pax < 0 or pax > profile.seats:
        await _reply(callback, f"Число пассажиров должно быть от 0 до {profile.seats}.")
        return
    await state.update_data(passengers=pax)
    await state.set_state(None)
    data = await state.get_data()
    await _reply(callback, _preview_text(data), _confirm_kb())


@router.message(PlanForm.passengers)
async def on_passengers(message: Message, state: FSMContext) -> None:
    data = await state.get_data()
    profile = get_profile(str(data.get("aircraft") or "A320"))
    try:
        pax = int((message.text or "").strip())
    except ValueError:
        await message.answer("Введите целое число пассажиров, например 150:")
        return
    if pax < 0 or pax > profile.seats:
        await message.answer(f"Число пассажиров должно быть от 0 до {profile.seats}. Попробуйте ещё раз:")
        return
    await state.update_data(passengers=pax)
    await state.set_state(None)
    data = await state.get_data()
    await message.answer(_preview_text(data), reply_markup=_confirm_kb())


def _preview_text(data: dict[str, Any]) -> str:
    dep = find_airport(str(data.get("departure")), settings.airports_csv)
    arr = find_airport(str(data.get("arrival")), settings.airports_csv)
    return (
        "Проверьте параметры перед расчётом:\n\n"
        + _summary(data)
        + "\n\nПосле подтверждения маршрут, топливо и загрузка будут рассчитаны"
        + (" (с попыткой получить OFP из SimBrief)." if settings.simbrief_configured else " локально.")
        + (f"\nАэродромы: {dep.name} → {arr.name}" if dep and arr else "")
    )


@router.callback_query(F.data == "plan:confirm")
async def cb_confirm(callback: CallbackQuery, state: FSMContext) -> None:
    data = await state.get_data()
    dep_code = str(data.get("departure") or "")
    arr_code = str(data.get("arrival") or "")
    aircraft = str(data.get("aircraft") or "")
    dep = find_airport(dep_code, settings.airports_csv)
    arr = find_airport(arr_code, settings.airports_csv)
    if not dep or not arr or not aircraft:
        await _reply(callback, "Данные плана неполные. Начните заново.", _main_kb())
        await state.clear()
        return

    profile = get_profile(aircraft)
    cruise_alt = int(data.get("cruise_alt") or profile.default_alt)
    passengers = int(data.get("passengers") or 0)
    callsign = f"FP{random.randint(100, 999)}"

    plan = build_route(
        dep,
        arr,
        cruise_alt=cruise_alt,
        aircraft=aircraft,
        callsign=callsign,
        cruise_kts=profile.cruise_kts,
    )
    fuel = calculate_fuel(
        FuelInput(
            distance_nm=plan.distance_nm,
            aircraft=aircraft,
            passengers=passengers,
            cruise_alt=cruise_alt,
            cruise_kts=profile.cruise_kts,
        )
    )
    plan.passengers = passengers
    plan.fuel_kg = fuel.block_fuel_kg
    plan.payload_kg = fuel.payload_kg
    plan.zfw_kg = fuel.zfw_kg
    plan.tow_kg = fuel.tow_kg
    plan.landing_fuel_kg = fuel.landing_fuel_kg
    plan.ete_min = fuel.ete_min
    source = "local"

    if settings.simbrief_configured:
        try:
            sb_plan = await fetch_flightplan(dep.ident, arr.ident, aircraft, settings=settings)
            # Сохраняем введённое пользователем число пассажиров и пересчитываем массы.
            sb_plan.passengers = passengers
            sb_plan.callsign = sb_plan.callsign or callsign
            sb_plan.payload_kg = fuel.payload_kg
            sb_plan.zfw_kg = fuel.zfw_kg
            sb_plan.tow_kg = fuel.zfw_kg + max(0.0, sb_plan.fuel_kg - fuel.taxi_fuel_kg)
            plan = sb_plan
            source = "simbrief"
        except SimBriefError as exc:
            plan.simbrief_note = f"SimBrief недоступен ({exc}); выполнен локальный расчёт."

    plan_dict = plan.to_dict()
    plan_dict["source"] = source
    plan_dict["aircraft"] = aircraft
    plan_dict["passengers"] = passengers
    plan_dict["cruise_alt"] = cruise_alt
    if source == "local" and getattr(plan, "simbrief_note", ""):
        plan_dict["simbrief_note"] = plan.simbrief_note
    plan_dict.pop("waypoints_raw", None)

    try:
        plan_id = await db.save_plan(callback.from_user.id if callback.from_user else 0, plan_dict)
    except Exception as exc:
        await _reply(callback, f"Не удалось сохранить план: {exc}", _main_kb())
        return
    plan_dict["id"] = plan_id
    await state.clear()
    text = _saved_summary(plan_dict)
    if fuel.warnings and source == "local":
        text += "\n\n⚠️ " + "\n⚠️ ".join(fuel.warnings)
    text += "\n\nСкачайте файл для симулятора:"
    await _reply(callback, text, _export_kb(plan_id))


@router.message(Command("history"))
async def cmd_history(message: Message) -> None:
    await _send_history(message)


@router.callback_query(F.data == "history:show")
async def cb_history(callback: CallbackQuery) -> None:
    await _send_history(callback)


async def _send_history(event: Message | CallbackQuery) -> None:
    chat_id = event.from_user.id if event.from_user else 0
    plans = await db.list_plans(chat_id, limit=10)
    if not plans:
        await _reply(event, "История пуста. Создайте первый план!", _main_kb())
        return
    rows: list[list[tuple[str, str]]] = []
    lines = ["🗂 Последние планы:"]
    for plan in plans:
        date = str(plan.get("created_at") or "")[:16].replace("T", " ")
        lines.append(
            f"#{plan['id']} {plan.get('departure')} → {plan.get('arrival')} "
            f"({plan.get('aircraft')}), {float(plan.get('distance_nm', 0)):.0f} NM, {date}"
        )
        rows.append(
            [
                (
                    f"#{plan['id']} {plan.get('departure')}→{plan.get('arrival')}",
                    f"hist:{plan['id']}",
                )
            ]
        )
    rows.append([("✈️ Новый план", "plan:new")])
    await _reply(event, "\n".join(lines), _kb(rows))


@router.callback_query(F.data.startswith("hist:"))
async def cb_plan_details(callback: CallbackQuery) -> None:
    try:
        plan_id = int((callback.data or "").split(":", 1)[1])
    except ValueError:
        await callback.answer("Некорректный номер плана", show_alert=True)
        return
    chat_id = callback.from_user.id if callback.from_user else 0
    plan = await db.get_plan(chat_id, plan_id)
    if not plan:
        await _reply(callback, "План не найден.", _main_kb())
        return
    await _reply(callback, f"План #{plan_id}\n\n" + _saved_summary(plan), _export_kb(plan_id))


@router.callback_query(F.data.startswith("exp:"))
async def cb_export(callback: CallbackQuery) -> None:
    parts = (callback.data or "").split(":")
    if len(parts) != 3:
        await callback.answer("Некорректная команда", show_alert=True)
        return
    fmt, raw_id = parts[1], parts[2]
    try:
        plan_id = int(raw_id)
    except ValueError:
        await callback.answer("Некорректный номер плана", show_alert=True)
        return
    chat_id = callback.from_user.id if callback.from_user else 0
    plan_dict = await db.get_plan(chat_id, plan_id)
    if not plan_dict:
        await _reply(callback, "План не найден.", _main_kb())
        return
    try:
        plan = FlightPlan.from_dict(plan_dict)
        payload = export_bytes(plan, fmt)
        filename = export_filename(plan, fmt)
    except Exception as exc:
        await _reply(callback, f"Ошибка экспорта: {exc}", _main_kb())
        return
    await callback.answer("Файл готов")
    if callback.message:
        await callback.message.answer_document(
            BufferedInputFile(payload, filename=filename),
            caption=f"План #{plan_id}: {plan.departure} → {plan.arrival} ({filename})",
            reply_markup=_export_kb(plan_id),
        )


@router.message(Command("weather"))
async def cmd_weather(message: Message, command: CommandObject, state: FSMContext) -> None:
    icao = (command.args or "").strip()
    if not icao:
        await state.set_state(PlanForm.weather)
        await message.answer(
            "Введите ICAO аэродрома для METAR/TAF (например UUEE):",
            reply_markup=_kb([[("❌ Отмена", "plan:cancel")]]),
        )
        return
    await _send_weather(message, icao, state)


@router.callback_query(F.data == "weather:ask")
async def cb_weather_ask(callback: CallbackQuery, state: FSMContext) -> None:
    await state.set_state(PlanForm.weather)
    await _reply(
        callback,
        "Введите ICAO аэродрома для METAR/TAF (например UUEE):",
        _kb([[("❌ Отмена", "plan:cancel")]]),
    )


@router.message(PlanForm.weather)
async def on_weather_code(message: Message, state: FSMContext) -> None:
    await _send_weather(message, (message.text or "").strip(), state)


async def _send_weather(message: Message, icao: str, state: FSMContext) -> None:
    code = icao.upper().strip()
    airport = find_airport(code, settings.airports_csv)
    if not airport and (len(code) < 3 or not code.isalnum()):
        await message.answer("Похоже, это не код аэродрома. Введите ICAO, например UUEE:")
        return
    await state.clear()
    status = await message.answer(f"Запрашиваю погоду для {code}...")
    metar = await fetch_metar(code, settings)
    taf = await fetch_taf(code, settings)
    lines = [f"🌤 Погода {code}" + (f" — {airport.name}" if airport else "")]
    if metar:
        lines.append("\nMETAR:\n" + metar.raw)
        lines.append("\n" + metar.summary_ru())
        if metar.wind_dir is not None and metar.wind_kt is not None:
            # Типовые ВПП подбираем по направлению ветра, если справочник ВПП не подключён.
            runways = {"основная (курс ветра)": float(metar.wind_dir)}
            best = best_runway(metar.wind_dir, metar.wind_kt, runways, metar.gust_kt)
            if best:
                lines.append(
                    f"Рекомендуемая ВПП: курс {metar.wind_dir:03d}°, "
                    f"встречная {best[0]['headwind']} узл., боковая {best[0]['crosswind']} узл."
                )
    else:
        lines.append("METAR недоступен (нет связи с aviationweather.gov или неверный ICAO).")
    if taf:
        raw = taf.raw
        if len(raw) > 1200:
            raw = raw[:1200] + "…"
        lines.append("\nTAF:\n" + raw)
    else:
        lines.append("\nTAF недоступен.")
    text = "\n".join(lines)
    try:
        await status.edit_text(text)
    except Exception:
        await message.answer(text)


@router.message(Command("simbrief"))
async def cmd_simbrief(message: Message, command: CommandObject, state: FSMContext) -> None:
    args = (command.args or "").split()
    if len(args) < 2:
        await message.answer("Использование: /simbrief UUEE EGLL [B738]\nНужен настроенный SIMBRIEF_USERNAME или SIMBRIEF_API_KEY.")
        return
    if not settings.simbrief_configured:
        await message.answer(
            "SimBrief не настроен. Добавьте SIMBRIEF_USERNAME (номер пилота SimBrief) "
            "и/или SIMBRIEF_API_KEY в переменные окружения."
        )
        return
    dep, arr = args[0].upper(), args[1].upper()
    aircraft = args[2].upper() if len(args) > 2 else ""
    await message.answer(f"Запрашиваю план {dep} → {arr} в SimBrief...")
    try:
        plan = await fetch_flightplan(dep, arr, aircraft, settings=settings)
    except SimBriefError as exc:
        await message.answer(f"SimBrief: {exc}")
        return
    chat_id = message.from_user.id if message.from_user else (message.chat.id if message.chat else 0)
    plan_id = await db.save_plan(chat_id, plan.to_dict())
    await message.answer(
        f"План #{plan_id} из SimBrief готов:\n\n" + _saved_summary(plan.to_dict()),
        reply_markup=_export_kb(plan_id),
    )


@router.message(Command("id"))
async def cmd_id(message: Message) -> None:
    await message.answer(f"Ваш chat_id: {message.chat.id}")


@router.message(F.text)
async def fallback_text(message: Message, state: FSMContext) -> None:
    current = await state.get_state()
    if current:
        return
    await message.answer(
        "Я не понял команду. Нажмите «Создать план» или используйте /help.",
        reply_markup=_main_kb(),
    )
