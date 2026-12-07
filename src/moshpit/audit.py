"""Append-only audit log. Call record() inside the same transaction as the change."""

import json
import sqlite3

from moshpit.db import dumps, new_uid, now


def record(
    conn: sqlite3.Connection,
    project_id: str | None,
    action: str,
    object_type: str,
    object_id: str,
    detail: dict | None = None,
    actor_type: str = "human",
    actor_id: str = "local",
) -> None:
    ts = now()
    conn.execute(
        "INSERT INTO audit_event (uid, project_id, ts, actor_type, actor_id, action, object_type,"
        " object_id, detail, created_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
        (new_uid(), project_id, ts, actor_type, actor_id, action, object_type, object_id,
         dumps(detail or {}), ts),
    )


def list_events(conn: sqlite3.Connection, project_id: str, cursor: int | None = None, limit: int = 50):
    """Newest first. Returns (items, next_cursor); cursor is the last id of the previous page."""
    sql = "SELECT * FROM audit_event WHERE project_id = ?"
    args: list = [project_id]
    if cursor is not None:
        sql += " AND id < ?"
        args.append(cursor)
    sql += " ORDER BY id DESC LIMIT ?"
    args.append(limit + 1)
    rows = conn.execute(sql, args).fetchall()
    items = [{**dict(r), "detail": json.loads(r["detail"])} for r in rows[:limit]]
    return items, (items[-1]["id"] if len(rows) > limit else None)
