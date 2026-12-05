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


def read(since_ms: int = 0, app: str = "", q: str = "", category: str = "", limit: int = 100, raw: bool = False) -> dict:
    """Read-only look for the connector: newest first, plus how many there are per app. Only this table."""
    limit = max(1, min(int(limit or 100), 500))
    where, args = ["at_ms >= ?"], [int(since_ms or 0)]
    if app:
        where.append("(LOWER(app) LIKE ? OR LOWER(app_id) LIKE ?)")
        args += [f"%{app.lower()}%"] * 2
    if category:
        where.append("category = ?")
        args.append(category)
    if q:
        where.append("(LOWER(title) LIKE ? OR LOWER(message) LIKE ?)")
        args += [f"%{q.lower()}%"] * 2
    cond = " AND ".join(where)
    conn = sqlite3.connect(_db())
    conn.row_factory = sqlite3.Row
    try:
        conn.execute(_SCHEMA)
        total = conn.execute(f"SELECT COUNT(*) FROM phone_notification_log WHERE {cond}", args).fetchone()[0]
        by_app = [dict(r) for r in conn.execute(
            f"SELECT app_id, COUNT(*) AS n FROM phone_notification_log WHERE {cond} GROUP BY app_id ORDER BY n DESC LIMIT 50", args)]
        rows = [dict(r) for r in conn.execute(
            f"SELECT * FROM phone_notification_log WHERE {cond} ORDER BY id DESC LIMIT ?", args + [limit])]
    finally:
        conn.close()
    if not raw:
        for r in rows:
            r.pop("raw", None)
    return {"total": total, "returned": len(rows), "byApp": by_app, "entries": rows}
