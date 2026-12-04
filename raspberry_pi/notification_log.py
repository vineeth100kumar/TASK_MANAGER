"""
notification_log.py - every phone notification Sage sees, kept for good.

One row per notification, in its own table in the Sage database (not synced to
the app). Raw material for later work such as sorting notifications by what
they need; nothing reads it yet.
"""

import json
import os
import sqlite3
import time
from typing import List

_SCHEMA = """CREATE TABLE IF NOT EXISTS phone_notification_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    at_ms INTEGER NOT NULL,
    uid TEXT, app TEXT, app_id TEXT, title TEXT, message TEXT, category TEXT,
    important INTEGER, pre_existing INTEGER, can_act_positive INTEGER, can_act_negative INTEGER,
    raw TEXT
)"""


def _db() -> str:
    return os.getenv("SAGE_DB_PATH", "sage_sync.db")


def _row(item: dict) -> tuple:
    actions = item.get("actions") or {}
    return (int(item.get("at") or time.time() * 1000), str(item.get("id") or item.get("uid") or ""),
            item.get("app", ""), item.get("appId", ""), item.get("title", ""), item.get("message", ""),
            item.get("category", ""), int(bool(item.get("important"))), int(bool(item.get("preExisting"))),
            int(bool(actions.get("positive", item.get("positive")))), int(bool(actions.get("negative", item.get("negative")))),
            json.dumps(item, default=str))


def record_many(items: List[dict]) -> None:
    """Add notifications (the dicts Sage got from the phone), all in one transaction."""
    conn = sqlite3.connect(_db())
    try:
        conn.execute(_SCHEMA)
        conn.execute("CREATE INDEX IF NOT EXISTS phone_notification_log_at ON phone_notification_log (at_ms)")
        conn.executemany(
            "INSERT INTO phone_notification_log (at_ms, uid, app, app_id, title, message, category, important,"
            " pre_existing, can_act_positive, can_act_negative, raw) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            [_row(i) for i in items])
        conn.commit()
    finally:
        conn.close()


def record(item: dict) -> None:
    record_many([item])


def recent(limit: int = 100) -> List[dict]:
    conn = sqlite3.connect(_db())
    conn.row_factory = sqlite3.Row
    try:
        conn.execute(_SCHEMA)
        return [dict(r) for r in conn.execute("SELECT * FROM phone_notification_log ORDER BY id DESC LIMIT ?", (limit,))]
    finally:
        conn.close()
