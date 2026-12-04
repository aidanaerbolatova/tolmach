"""SQLite access: connection, migrations and small query helpers."""

import json
import os
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import aiosqlite

from tolmach.config import DEFAULT_SETTINGS

MIGRATIONS_DIR = Path(__file__).parent / "migrations"


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def new_id() -> str:
    return uuid.uuid4().hex


class Db:
    def __init__(self, conn: aiosqlite.Connection) -> None:
        self.conn = conn

    @classmethod
    async def open(cls, path: Path) -> "Db":
        conn = await aiosqlite.connect(path)
        os.chmod(path, 0o600)
        conn.row_factory = aiosqlite.Row
        await conn.execute("PRAGMA journal_mode=WAL")
        await conn.execute("PRAGMA foreign_keys=ON")
        db = cls(conn)
        await db._migrate()
        return db

    async def close(self) -> None:
        await self.conn.close()

    async def _migrate(self) -> None:
        """Apply numbered .sql files that are newer than PRAGMA user_version."""
        row = await self.one("PRAGMA user_version")
        current = row["user_version"] if row else 0
        for file in sorted(MIGRATIONS_DIR.glob("*.sql")):
            number = int(file.name.split("_")[0])
            if number > current:
                await self.conn.executescript(file.read_text())
                await self.conn.execute(f"PRAGMA user_version={number}")
                await self.conn.commit()

    # --- generic helpers ---------------------------------------------------

    async def all(self, sql: str, params: tuple = ()) -> list[dict[str, Any]]:
        async with self.conn.execute(sql, params) as cur:
            return [dict(r) for r in await cur.fetchall()]

    async def one(self, sql: str, params: tuple = ()) -> dict[str, Any] | None:
        async with self.conn.execute(sql, params) as cur:
            row = await cur.fetchone()
            return dict(row) if row else None

    async def run(self, sql: str, params: tuple = ()) -> None:
        await self.conn.execute(sql, params)
        await self.conn.commit()

    async def insert(self, table: str, values: dict[str, Any]) -> None:
        cols = ", ".join(values)
        marks = ", ".join("?" for _ in values)
        await self.run(f"INSERT INTO {table} ({cols}) VALUES ({marks})", tuple(values.values()))

    async def update(self, table: str, row_id: str, values: dict[str, Any]) -> None:
        if not values:
            return
        sets = ", ".join(f"{c} = ?" for c in values)
        await self.run(f"UPDATE {table} SET {sets} WHERE id = ?", (*values.values(), row_id))

    # --- settings ----------------------------------------------------------

    async def settings(self) -> dict[str, Any]:
        result = dict(DEFAULT_SETTINGS)
        for row in await self.all("SELECT key, value FROM settings"):
            result[row["key"]] = json.loads(row["value"])
        return result

    async def set_settings(self, values: dict[str, Any]) -> None:
        for key, value in values.items():
            if key in DEFAULT_SETTINGS:
                await self.conn.execute(
                    "INSERT INTO settings (key, value) VALUES (?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                    (key, json.dumps(value)),
                )
        await self.conn.commit()

    # --- search ------------------------------------------------------------

    async def index(self, kind: str, ref_id: str, session_id: str, text: str) -> None:
        if text.strip():
            await self.run(
                "INSERT INTO search_index (kind, ref_id, session_id, text) VALUES (?, ?, ?, ?)",
                (kind, ref_id, session_id, text[:20000]),
            )

    async def search(self, query: str) -> list[dict[str, Any]]:
        # Quote every word so user input is never parsed as FTS syntax.
        words = [w.replace('"', "") for w in query.split()]
        match = " ".join(f'"{w}"' for w in words if w)
        if not match:
            return []
        return await self.all(
            "SELECT i.kind, i.session_id, s.title, "
            "snippet(search_index, 3, '', '', ' … ', 14) AS snippet "
            "FROM search_index i JOIN sessions s ON s.id = i.session_id "
            "WHERE search_index MATCH ? ORDER BY rank LIMIT 50",
            (match,),
        )

    async def delete_session(self, session_id: str) -> None:
        await self.conn.execute("DELETE FROM search_index WHERE session_id = ?", (session_id,))
        await self.conn.execute("DELETE FROM sessions WHERE id = ?", (session_id,))
        await self.conn.commit()
