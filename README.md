# ✈️ FlightPlanner Bot — планировщик полётов для MSFS 2020/2024 и X-Plane 11/12

Telegram-бот на Python 3.12 и aiogram 3, который собирает план полёта, считает топливо и загрузку, показывает погоду METAR/TAF и отдаёт готовые файлы для симуляторов.

## Возможности

- выбор аэродрома вылета и прилёта по ICAO или IATA (OurAirports, плюс встроенный список основных аэродромов);
- выбор типа воздушного судна: A320, A321, B738, B77W, A359, CRJ9, AT76, C172;
- эшелон полёта, число пассажиров, расчёт коммерческой загрузки;
- маршрут по ортодромии с промежуточными точками, поддержка SID/STAR и облёт запретных полигонов в расчётном ядре;
- точный OFP из SimBrief (если настроен) с автоматическим откатом на локальный расчёт при недоступности API;
- топливо: руление, трат, contingency, резерв, alternate, holding, дополнительное топливо; проверка MTOW/MLW/максимума топлива;
- погода: METAR/TAF с aviationweather.gov, категория полёта, расчёт встречной/боковой составляющей ветра и подбор ВПП;
- экспорт плана:
  - `.pln` — Microsoft Flight Simulator 2020/2024;
  - `.fms` — X-Plane 11/12;
  - `.lnm` — Little Navmap;
- личный кабинет и история последних планов в SQLite;
- только сообщения и inline-кнопки, без громоздких reply-клавиатур.

## Структура проекта

```
bot/
  main.py               точка входа, запуск polling
  config.py             настройки из переменных окружения
  db.py                 SQLite: пользователи, история планов
  handlers/plan.py      сценарии Telegram: план, погода, история, экспорт
  services/
    airports.py         поиск аэродромов, OurAirports CSV
    route.py            ортодромия, маршрут, FlightPlan
    fuel.py             расчёт топлива и загрузки
    weather.py          METAR/TAF, ветер по ВПП
    simbrief.py         клиент SimBrief API
    export.py           экспорт .pln / .fms / .lnm
docker-compose.yml      запуск в Docker с volume для базы
Dockerfile              образ Python 3.12, non-root пользователь
env.example             пример переменных окружения
requirements.txt        зависимости
tests/test_core.py      офлайн-тесты ядра
```

## Быстрый старт (локально)

1. Установите Python 3.12 и зависимости:

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

2. Создайте `.env` из примера и заполните токен:

```bash
cp env.example .env
# отредактируйте .env: BOT_TOKEN=... от @BotFather
```

3. Загрузите переменные и запустите бота:

```bash
set -a
source .env
set +a
python -m bot.main
```

Бот работает через long polling, поэтому входящий порт и публичный домен не нужны.

## Запуск в Docker (рекомендуется для 24/7)

```bash
cp env.example .env
# укажите BOT_TOKEN и, при желании, SIMBRIEF_USERNAME/SIMBRIEF_API_KEY
docker compose up -d --build
docker compose logs -f
```

База SQLite хранится в именованном volume `bot_data` и переживает перезапуск контейнера. Для обновления:

```bash
docker compose up -d --build
```

Подойдёт любой хостинг с Docker (VPS, Timeweb Cloud, Selectel, Hetzner, Contabo). Боту хватит 1 vCPU / 256–512 МБ RAM и небольшого диска. Для продакшена можно добавить `restart: unless-stopped` (уже включён) и мониторинг логов.

## Настройка SimBrief

1. В профиле SimBrief найдите **Pilot ID** (числовой идентификатор) и укажите его в `SIMBRIEF_USERNAME`.
2. При использовании API-ключа укажите `SIMBRIEF_API_KEY` (и, если требуется, `SIMBRIEF_USERNAME`).
3. Перезапустите бота. При подтверждении плана бот попробует получить OFP из SimBrief; если API недоступен, выполнит локальный расчёт и сообщит об этом.

Без SimBrief бот полностью работоспособен на локальном расчёте маршрута и топлива. Команда `/simbrief DEP ARR [ТИП]` позволяет запросить план из SimBrief напрямую.

## Справочник аэродромов OurAirports

Встроенный список содержит основные аэродромы (UUEE, UUDD, EGLL, LFPG, EDDF, KJFK, KLAX, OMDB и др.). Для полного справочника скачайте CSV:

```bash
python -c "from bot.services.airports import download_ourairports; download_ourairports('data/airports.csv')"
```

и пропишите в `.env`:

```
AIRPORTS_CSV=data/airports.csv
```

## Команды бота

| Команда | Действие |
|---|---|
| `/start` | приветствие и главное меню |
| `/plan` | создать план полёта |
| `/weather ICAO` | METAR/TAF и ветер по ВПП |
| `/history` | последние сохранённые планы |
| `/simbrief DEP ARR [ТИП]` | получить OFP из SimBrief |
| `/help` | справка |

Основной сценарий: «Создать план» → код вылета → код прилёта → тип ВС → эшелон → число пассажиров → подтверждение → скачивание `.pln` / `.fms` / `.lnm`.

## Переменные окружения

| Переменная | По умолчанию | Описание |
|---|---|---|
| `BOT_TOKEN` | — | токен Telegram-бота, обязателен |
| `SIMBRIEF_USERNAME` | — | Pilot ID SimBrief |
| `SIMBRIEF_API_KEY` | — | ключ SimBrief API |
| `DB_PATH` | `data/flightplanner.sqlite3` | путь к SQLite |
| `REQUEST_TIMEOUT` | `15` | таймаут внешних запросов, сек |
| `WEATHER_BASE_URL` | `https://aviationweather.gov/api/data` | источник METAR/TAF |
| `AIRPORTS_CSV` | — | путь к CSV OurAirports |
| `LOG_LEVEL` | `INFO` | уровень логирования |

## Тесты

```bash
python -m pytest -q
```

Тесты офлайн, без обращения к сети: проверяют поиск аэродромов, расчёт ортодромии и облёта полигонов, топливо и ограничения, разбор METAR и ветер по ВПП, парсинг ответа SimBrief, экспорт всех трёх форматов, SQLite-хранилище и загрузку конфигурации.

## Ограничения и заметки

- Локальный расчёт топлива — упрощённая модель по часовому расходу, дальности и резервам; для точного OFP используйте SimBrief.
- В настоящее время ВПП для рекомендации по ветру подбирается по направлению ветра; справочник ВПП можно расширить в `services/weather.py`.
- Состояние диалога (FSM) хранится в памяти процесса. При перезапуске незавершённый диалог нужно начать заново; сохранённые планы из истории не пропадают.
- Бот рассчитан на один экземпляр процесса с одной SQLite-базой (см. `docker-compose.yml`).
- Внешние сервисы (aviationweather.gov, SimBrief) могут быть недоступны — бот обрабатывает ошибки и предлагает локальный расчёт/сообщает об отсутствии данных.
