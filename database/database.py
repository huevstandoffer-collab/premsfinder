"""SQLite через aiosqlite (запросы выполняются в отдельном потоке)."""
import asyncio
import json
from contextlib import asynccontextmanager
from dataclasses import fields
from datetime import datetime, timezone
from pathlib import Path

import aiosqlite

from database.models import SCAN_INTERRUPTED, SCAN_RUNNING, Scan, Stats, UserResult

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    telegram_id INTEGER PRIMARY KEY,
    username TEXT,
    first_name TEXT,
    last_name TEXT,
    is_premium INTEGER,
    has_collectible_gifts INTEGER,
    has_nft INTEGER,
    gifts_count INTEGER,
    gifts_data TEXT,
    scan_status TEXT NOT NULL,
    checked_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS scans (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    group_id INTEGER NOT NULL,
    group_username TEXT NOT NULL,
    group_title TEXT NOT NULL,
    chat_id INTEGER NOT NULL,
    message_id INTEGER,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    total_expected INTEGER,
    total_checked INTEGER NOT NULL DEFAULT 0,
    premium_count INTEGER NOT NULL DEFAULT 0,
    nft_count INTEGER NOT NULL DEFAULT 0,
    error_count INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL,
    note TEXT
);
CREATE TABLE IF NOT EXISTS scan_users (
    scan_id INTEGER NOT NULL REFERENCES scans(id) ON DELETE CASCADE,
    telegram_id INTEGER NOT NULL REFERENCES users(telegram_id) ON DELETE CASCADE,
    checked_at TEXT NOT NULL,
    PRIMARY KEY (scan_id, telegram_id)
);
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS idx_users_premium ON users(is_premium);
CREATE INDEX IF NOT EXISTS idx_users_nft ON users(has_nft);
CREATE INDEX IF NOT EXISTS idx_scan_users_user ON scan_users(telegram_id);
CREATE INDEX IF NOT EXISTS idx_scans_status ON scans(status);
CREATE UNIQUE INDEX IF NOT EXISTS idx_scans_one_running ON scans(group_id) WHERE status = 'running';
"""

# Новое значение UNKNOWN не затирает ранее подтверждённое.
UPSERT_USER = """
INSERT INTO users (telegram_id, username, first_name, last_name, is_premium,
    has_collectible_gifts, has_nft, gifts_count, gifts_data, scan_status, checked_at)
VALUES (?,?,?,?,?,?,?,?,?,?,?)
ON CONFLICT(telegram_id) DO UPDATE SET
    username = excluded.username,
    first_name = excluded.first_name,
    last_name = excluded.last_name,
    is_premium = COALESCE(excluded.is_premium, users.is_premium),
    has_collectible_gifts = COALESCE(excluded.has_collectible_gifts, users.has_collectible_gifts),
    has_nft = COALESCE(excluded.has_nft, users.has_nft),
    gifts_count = COALESCE(excluded.gifts_count, users.gifts_count),
    gifts_data = COALESCE(excluded.gifts_data, users.gifts_data),
    scan_status = excluded.scan_status,
    checked_at = excluded.checked_at
RETURNING is_premium, has_nft
"""

NFT_COLUMNS = ("has_nft", "has_collectible_gifts")


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _check_column(column: str) -> str:
    if column not in NFT_COLUMNS:
        raise ValueError(f"unknown column {column}")
    return column


class Database:
    def __init__(self, path: Path):
        self.path = path
        self._db: aiosqlite.Connection | None = None
        self._lock = asyncio.Lock()

    async def connect(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._db = await aiosqlite.connect(self.path, timeout=30)
        self._db.row_factory = aiosqlite.Row
        for pragma in ("journal_mode=WAL", "synchronous=FULL", "foreign_keys=ON", "secure_delete=ON"):
            await self._db.execute(f"PRAGMA {pragma}")
        await self._db.executescript(SCHEMA)
        await self._db.commit()

    async def close(self) -> None:
        if self._db:
            await self._db.close()
            self._db = None

    @asynccontextmanager
    async def _transaction(self):
        async with self._lock:
            try:
                yield self._db
                await self._db.commit()
            except BaseException:
                await self._db.rollback()
                raise

    async def _all(self, sql: str, args: tuple = ()) -> list[dict]:
        async with self._lock:
            async with self._db.execute(sql, args) as cursor:
                return [dict(row) for row in await cursor.fetchall()]

    async def _write(self, sql: str, args: tuple = ()) -> int:
        async with self._transaction() as db:
            cursor = await db.execute(sql, args)
            return cursor.lastrowid

    # --- сканирования ---
    async def create_scan(self, group_id: int, username: str, title: str, chat_id: int,
                          message_id: int | None) -> int:
        return await self._write(
            "INSERT INTO scans (group_id, group_username, group_title, chat_id, message_id, started_at, status)"
            " VALUES (?,?,?,?,?,?,?)",
            (group_id, username, title, chat_id, message_id, now(), SCAN_RUNNING),
        )

    async def get_scan(self, scan_id: int) -> Scan | None:
        rows = await self._all("SELECT * FROM scans WHERE id = ?", (scan_id,))
        return Scan(**{f.name: rows[0][f.name] for f in fields(Scan)}) if rows else None

    async def unfinished_scans(self) -> list[Scan]:
        rows = await self._all(
            "SELECT id FROM scans WHERE status IN (?, ?) ORDER BY id DESC", (SCAN_RUNNING, SCAN_INTERRUPTED)
        )
        return [await self.get_scan(row["id"]) for row in rows]

    async def set_scan_status(self, scan_id: int, status: str, note: str | None = None) -> None:
        finished = None if status == SCAN_RUNNING else now()
        await self._write(
            "UPDATE scans SET status = ?, note = ?, finished_at = ? WHERE id = ?", (status, note, finished, scan_id)
        )

    async def set_scan_total(self, scan_id: int, total: int) -> None:
        await self._write("UPDATE scans SET total_expected = ? WHERE id = ?", (total, scan_id))

    async def set_scan_message(self, scan_id: int, message_id: int) -> None:
        await self._write("UPDATE scans SET message_id = ? WHERE id = ?", (message_id, scan_id))

    async def scanned_ids(self, scan_id: int) -> set[int]:
        rows = await self._all("SELECT telegram_id FROM scan_users WHERE scan_id = ?", (scan_id,))
        return {row["telegram_id"] for row in rows}

    # --- результаты ---
    async def save_result(self, scan_id: int, user: UserResult) -> None:
        """Пользователь, связь со сканом и счётчики пишутся одной транзакцией."""
        gifts = user.gifts
        stamp = now()
        data = None if gifts.gifts is None else json.dumps(gifts.gifts, ensure_ascii=False)
        async with self._transaction() as db:
            async with db.execute(UPSERT_USER, (
                user.telegram_id, user.username, user.first_name, user.last_name, user.is_premium,
                gifts.has_collectible, gifts.has_nft, gifts.count, data, user.scan_status, stamp,
            )) as cursor:
                saved = await cursor.fetchone()
            link = await db.execute(
                "INSERT OR IGNORE INTO scan_users (scan_id, telegram_id, checked_at) VALUES (?,?,?)",
                (scan_id, user.telegram_id, stamp),
            )
            if link.rowcount:
                await db.execute(
                    "UPDATE scans SET total_checked = total_checked + 1, premium_count = premium_count + ?,"
                    " nft_count = nft_count + ?, error_count = error_count + ? WHERE id = ?",
                    (int(saved["is_premium"] == 1), int(saved["has_nft"] == 1),
                     int(user.scan_status != "OK"), scan_id),
                )

    async def get_user(self, telegram_id: int) -> dict | None:
        rows = await self._all("SELECT * FROM users WHERE telegram_id = ?", (telegram_id,))
        return rows[0] if rows else None

    async def stats(self, scan_id: int | None = None, nft_column: str = "has_nft") -> Stats:
        nft = _check_column(nft_column)
        source = "users u"
        args: tuple = ()
        if scan_id is not None:
            source = "users u JOIN scan_users s ON s.telegram_id = u.telegram_id AND s.scan_id = ?"
            args = (scan_id,)
        p, n = "u.is_premium", f"u.{nft}"
        rows = await self._all(f"""
            SELECT COUNT(*) AS total,
                COUNT(*) FILTER (WHERE {p} = 1) AS premium,
                COUNT(*) FILTER (WHERE {n} = 1) AS nft,
                COUNT(*) FILTER (WHERE u.has_collectible_gifts = 1) AS collectible,
                COUNT(*) FILTER (WHERE {p} = 1 AND {n} = 1) AS "both",
                COUNT(*) FILTER (WHERE {p} = 1 AND {n} = 0) AS premium_only,
                COUNT(*) FILTER (WHERE {p} = 0 AND {n} = 1) AS nft_only,
                COUNT(*) FILTER (WHERE {p} = 0 AND {n} = 0) AS neither,
                COUNT(*) FILTER (WHERE {p} IS NULL OR {n} IS NULL) AS unknown
            FROM {source}""", args)
        return Stats(**rows[0])

    async def export_rows(self, kind: str, nft_column: str = "has_nft") -> list[dict]:
        nft = _check_column(nft_column)
        where = {
            "all": "1", "premium": "is_premium = 1", "nft": f"{nft} = 1",
            "both": f"is_premium = 1 AND {nft} = 1",
        }[kind]
        return await self._all(f"SELECT * FROM users WHERE {where} ORDER BY telegram_id")

    async def delete_all(self) -> None:
        async with self._transaction() as db:
            for table in ("scan_users", "scans", "users"):
                await db.execute(f"DELETE FROM {table}")
        async with self._lock:
            await self._db.execute("PRAGMA wal_checkpoint(TRUNCATE)")

    async def delete_user(self, telegram_id: int) -> bool:
        async with self._transaction() as db:
            cursor = await db.execute("DELETE FROM users WHERE telegram_id = ?", (telegram_id,))
            return cursor.rowcount > 0

    # --- настройки ---
    async def nft_column(self) -> str:
        rows = await self._all("SELECT value FROM settings WHERE key = 'nft_column'")
        return rows[0]["value"] if rows else "has_nft"

    async def set_nft_column(self, column: str) -> None:
        await self._write(
            "INSERT INTO settings (key, value) VALUES ('nft_column', ?)"
            " ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (_check_column(column),),
        )
