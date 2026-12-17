"""Простое асинхронное хранилище SQLite для пользователей и планов полётов."""
from __future__ import annotations

import asyncio
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    chat_id INTEGER PRIMARY KEY,
    username TEXT,
    first_name TEXT,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS flight_plans (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_id INTEGER NOT NULL,
    callsign TEXT NOT NULL DEFAULT '',
    departure TEXT NOT NULL,
    arrival TEXT NOT NULL,
    alternate TEXT NOT NULL DEFAULT '',
    aircraft TEXT NOT NULL DEFAULT '',
    distance_nm REAL NOT NULL DEFAULT 0,
    ete_min INTEGER NOT NULL DEFAULT 0,
    fuel_kg REAL NOT NULL DEFAULT 0,
    passengers INTEGER NOT NULL DEFAULT 0,
    payload_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_plans_chat ON flight_plans(chat_id, id DESC);
"""


class Database:
    def __init__(self, path: str | Path = "data/flightplanner.sqlite3") -> None:
        self.path = str(path)
        self._lock = asyncio.Lock()

    def _connect(self) -> sqlite3.Connection:
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.path, timeout=10)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        return conn

    async def init(self) -> None:
        async with self._lock:
            await asyncio.to_thread(self._init_sync)

    def _init_sync(self) -> None:
        conn = self._connect()
        try:
            conn.executescript(SCHEMA)
            conn.commit()
        finally:
            conn.close()

    async def upsert_user(self, chat_id: int, username: str = "", first_name: str = "") -> None:
        async with self._lock:
            await asyncio.to_thread(
                self._upsert_user_sync, int(chat_id), username or "", first_name or ""
            )

    def _upsert_user_sync(self, chat_id: int, username: str, first_name: str) -> None:
        conn = self._connect()
        try:
            conn.execute(
                """
                INSERT INTO users(chat_id, username, first_name, created_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(chat_id) DO UPDATE SET
                    username = excluded.username,
                    first_name = excluded.first_name
                """,
                (chat_id, username, first_name, _now()),
            )
            conn.commit()
        finally:
            conn.close()

    async def save_plan(self, chat_id: int, plan: dict[str, Any]) -> int:
        async with self._lock:
            return await asyncio.to_thread(self._save_plan_sync, int(chat_id), plan)

    def _save_plan_sync(self, chat_id: int, plan: dict[str, Any]) -> int:
        payload = json.dumps(plan, ensure_ascii=False, default=_json_default)
        conn = self._connect()
        try:
            cur = conn.execute(
                """
                INSERT INTO flight_plans(
                    chat_id, callsign, departure, arrival, alternate, aircraft,
                    distance_nm, ete_min, fuel_kg, passengers, payload_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    chat_id,
                    str(plan.get("callsign", "")),
                    str(plan.get("departure", "")),
                    str(plan.get("arrival", "")),
                    str(plan.get("alternate", "") or ""),
                    str(plan.get("aircraft", "")),
                    float(plan.get("distance_nm", 0) or 0),
                    int(plan.get("ete_min", 0) or 0),
                    float(plan.get("fuel_kg", 0) or 0),
                    int(plan.get("passengers", 0) or 0),
                    payload,
                    _now(),
                ),
            )
            conn.commit()
            return int(cur.lastrowid)
        finally:
            conn.close()

    async def list_plans(self, chat_id: int, limit: int = 10) -> list[dict[str, Any]]:
        async with self._lock:
            return await asyncio.to_thread(self._list_plans_sync, int(chat_id), int(limit))

    def _list_plans_sync(self, chat_id: int, limit: int) -> list[dict[str, Any]]:
        conn = self._connect()
        try:
            rows = conn.execute(
                """
                SELECT id, chat_id, callsign, departure, arrival, alternate, aircraft,
                       distance_nm, ete_min, fuel_kg, passengers, payload_json, created_at
                FROM flight_plans WHERE chat_id = ? ORDER BY id DESC LIMIT ?
                """,
                (chat_id, max(1, min(limit, 50))),
            ).fetchall()
            return [self._row_to_plan(row) for row in rows]
        finally:
            conn.close()

    async def get_plan(self, chat_id: int, plan_id: int) -> dict[str, Any] | None:
        async with self._lock:
            return await asyncio.to_thread(self._get_plan_sync, int(chat_id), int(plan_id))

    def _get_plan_sync(self, chat_id: int, plan_id: int) -> dict[str, Any] | None:
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT * FROM flight_plans WHERE id = ? AND chat_id = ?",
                (plan_id, chat_id),
            ).fetchone()
            return self._row_to_plan(row) if row else None
        finally:
            conn.close()

    async def delete_plan(self, chat_id: int, plan_id: int) -> bool:
        async with self._lock:
            return await asyncio.to_thread(self._delete_plan_sync, int(chat_id), int(plan_id))

    def _delete_plan_sync(self, chat_id: int, plan_id: int) -> bool:
        conn = self._connect()
        try:
            cur = conn.execute(
                "DELETE FROM flight_plans WHERE id = ? AND chat_id = ?",
                (plan_id, chat_id),
            )
            conn.commit()
            return cur.rowcount > 0
        finally:
            conn.close()

    @staticmethod
    def _row_to_plan(row: sqlite3.Row) -> dict[str, Any]:
        try:
            data = json.loads(row["payload_json"])
        except (TypeError, ValueError):
            data = {}
        if not isinstance(data, dict):
            data = {}
        data.update(
            {
                "id": row["id"],
                "chat_id": row["chat_id"],
                "callsign": row["callsign"],
                "departure": row["departure"],
                "arrival": row["arrival"],
                "alternate": row["alternate"],
                "aircraft": row["aircraft"],
                "distance_nm": row["distance_nm"],
                "ete_min": row["ete_min"],
                "fuel_kg": row["fuel_kg"],
                "passengers": row["passengers"],
                "created_at": row["created_at"],
            }
        )
        return data


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _json_default(value: Any) -> Any:
    if hasattr(value, "__dict__"):
        return value.__dict__
    return str(value)
