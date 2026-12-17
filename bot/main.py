"""Точка входа Telegram-бота-планировщика."""
from __future__ import annotations

import asyncio
import logging
import os

from aiogram import Bot, Dispatcher
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import BotCommand

from .config import get_settings
from .db import Database
from .handlers.plan import router as plan_router

logger = logging.getLogger(__name__)

COMMANDS = [
    BotCommand(command="start", description="Запустить бота"),
    BotCommand(command="plan", description="Создать план полёта"),
    BotCommand(command="weather", description="METAR/TAF по аэродрому"),
    BotCommand(command="history", description="История планов"),
    BotCommand(command="simbrief", description="План из SimBrief"),
    BotCommand(command="help", description="Справка"),
]


async def _start_health_server(port: int):
    """Минимальный HTTP-сервер для health-проверок облачного хостинга."""
    from aiohttp import web

    app = web.Application()

    async def health(_request: web.Request) -> web.Response:
        return web.json_response({"status": "ok"})

    app.router.add_get("/", health)
    app.router.add_get("/health", health)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "0.0.0.0", port)
    await site.start()
    logger.info("Health-сервер слушает порт %s", port)
    return runner


def _health_port() -> int:
    raw = os.getenv("PORT", "").strip()
    try:
        return int(raw)
    except ValueError:
        return 0


async def main() -> None:
    settings = get_settings()
    logging.basicConfig(
        level=getattr(logging, settings.log_level, logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    if not settings.bot_token:
        raise SystemExit(
            "Не задан BOT_TOKEN. Получите токен у @BotFather и укажите его в переменной окружения BOT_TOKEN."
        )

    db = Database(settings.db_path)
    await db.init()

    bot = Bot(token=settings.bot_token)
    dp = Dispatcher(storage=MemoryStorage())
    dp.include_router(plan_router)

    health_runner = None
    port = _health_port()
    if port:
        health_runner = await _start_health_server(port)

    try:
        await bot.set_my_commands(COMMANDS)
        logger.info("Бот запущен. База данных: %s", settings.db_path)
        await dp.start_polling(bot)
    finally:
        if health_runner is not None:
            await health_runner.cleanup()
        await bot.session.close()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except (KeyboardInterrupt, SystemExit) as exc:
        if str(exc) not in ("0", ""):
            logger.error("%s", exc)
