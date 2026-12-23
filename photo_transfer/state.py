"""Local SQLite record of what was found and what was uploaded, so a transfer can stop and resume."""

from __future__ import annotations

import sqlite3
import time
from dataclasses import dataclass

PENDING, UPLOADED, FAILED, SKIPPED = "pending", "uploaded", "failed", "skipped"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS items (
    sha256        TEXT PRIMARY KEY,   -- one row per unique file content
    file_name     TEXT NOT NULL,
    location      TEXT NOT NULL,      -- where to read it from
    size          INTEGER NOT NULL,
    taken_time    INTEGER,            -- from the Takeout .json, unix seconds
    status        TEXT NOT NULL DEFAULT 'pending',
    media_item_id TEXT,
    error         TEXT,
    attempts      INTEGER NOT NULL DEFAULT 0,
    updated_at    REAL
);
CREATE INDEX IF NOT EXISTS items_status ON items(status);
CREATE TABLE IF NOT EXISTS seen (
    location TEXT PRIMARY KEY,        -- every media file scanned, duplicates included
    sha256   TEXT NOT NULL
);
"""


@dataclass
class Item:
    sha256: str
    file_name: str
    location: str
    size: int
    taken_time: int | None
    attempts: int


class Store:
    def __init__(self, path: str):
        self.db = sqlite3.connect(path)
        self.db.executescript(_SCHEMA)

    def close(self) -> None:
        self.db.close()

    # --- scanning -------------------------------------------------------------
    def is_seen(self, location: str) -> bool:
        return self.db.execute("SELECT 1 FROM seen WHERE location=?", (location,)).fetchone() is not None

    def add(self, sha256: str, file_name: str, location: str, size: int, taken: int | None) -> bool:
        """Record a scanned file. Returns True if its content is new, False if a duplicate."""
        with self.db:
            self.db.execute("INSERT OR IGNORE INTO seen(location, sha256) VALUES (?,?)", (location, sha256))
            cur = self.db.execute(
                "INSERT OR IGNORE INTO items(sha256, file_name, location, size, taken_time, updated_at)"
                " VALUES (?,?,?,?,?,?)",
                (sha256, file_name, location, size, taken, time.time()),
            )
            if cur.rowcount:
                return True
            if taken is not None:
                self.db.execute(
                    "UPDATE items SET taken_time=? WHERE sha256=? AND taken_time IS NULL", (taken, sha256)
                )
            return False

    def skip(self, sha256: str, reason: str) -> None:
        with self.db:
            self.db.execute(
                "UPDATE items SET status=?, error=?, updated_at=? WHERE sha256=? AND status=?",
                (SKIPPED, reason, time.time(), sha256, PENDING),
            )

    # --- uploading ------------------------------------------------------------
    def pending(self, limit: int | None = None) -> list[Item]:
        sql = (
            "SELECT sha256, file_name, location, size, taken_time, attempts FROM items"
            " WHERE status=? ORDER BY taken_time IS NULL, taken_time, file_name"
        )
        args: tuple = (PENDING,)
        if limit:
            sql += " LIMIT ?"
            args += (limit,)
        return [Item(*row) for row in self.db.execute(sql, args)]

    def mark_uploaded(self, sha256: str, media_item_id: str) -> None:
        with self.db:
            self.db.execute(
                "UPDATE items SET status=?, media_item_id=?, error=NULL, attempts=attempts+1, updated_at=?"
                " WHERE sha256=?",
                (UPLOADED, media_item_id, time.time(), sha256),
            )

    def mark_failed(self, sha256: str, error: str) -> None:
        with self.db:
            self.db.execute(
                "UPDATE items SET status=?, error=?, attempts=attempts+1, updated_at=? WHERE sha256=?",
                (FAILED, error[:1000], time.time(), sha256),
            )

    def retry_failed(self) -> int:
        with self.db:
            return self.db.execute(
                "UPDATE items SET status=?, error=NULL WHERE status=?", (PENDING, FAILED)
            ).rowcount

    # --- reporting ------------------------------------------------------------
    def counts(self) -> dict[str, tuple[int, int]]:
        """status -> (number of items, total bytes)"""
        out = {s: (0, 0) for s in (PENDING, UPLOADED, FAILED, SKIPPED)}
        for status, n, size in self.db.execute(
            "SELECT status, COUNT(*), COALESCE(SUM(size),0) FROM items GROUP BY status"
        ):
            out[status] = (n, size)
        return out

    def seen_count(self) -> int:
        return self.db.execute("SELECT COUNT(*) FROM seen").fetchone()[0]

    def problems(self, status: str, limit: int = 50) -> list[tuple[str, str, str]]:
        return list(
            self.db.execute(
                "SELECT file_name, location, COALESCE(error,'') FROM items WHERE status=?"
                " ORDER BY updated_at DESC LIMIT ?",
                (status, limit),
            )
        )
