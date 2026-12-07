"""SQLite access: connection factory, schema at startup, small helpers."""

import json
import os
import secrets
import sqlite3
import time
from datetime import datetime, timezone
from importlib import resources
from pathlib import Path

SCHEMA_VERSION = 2
_ULID_CHARS = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def new_uid() -> str:
    """Sortable ULID: 48 bit ms timestamp plus 80 random bits, Crockford base32."""
    n = (int(time.time() * 1000) << 80) | secrets.randbits(80)
    return "".join(_ULID_CHARS[(n >> (5 * i)) & 31] for i in reversed(range(26)))


def default_db_path() -> Path:
    return Path(os.environ.get("MOSHPIT_DB", Path.home() / ".moshpit" / "moshpit.db"))


def connect(path: Path | str) -> sqlite3.Connection:
    conn = sqlite3.connect(str(path), timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db(path: Path | str) -> None:
    """Create the file if needed and apply schema.sql. Refuses a newer schema."""
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = connect(path)
    try:
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("CREATE TABLE IF NOT EXISTS schema_version (version INTEGER NOT NULL)")
        current = conn.execute("SELECT MAX(version) AS v FROM schema_version").fetchone()["v"] or 0
        if current > SCHEMA_VERSION:
            raise RuntimeError(f"database schema {current} is newer than this moshpit ({SCHEMA_VERSION})")
        if current < SCHEMA_VERSION:
            conn.executescript(resources.files("moshpit").joinpath("schema.sql").read_text())
            _add_columns(conn)
            conn.execute("INSERT INTO schema_version (version) VALUES (?)", (SCHEMA_VERSION,))
            conn.commit()
    finally:
        conn.close()


def _add_columns(conn: sqlite3.Connection) -> None:
    """Version 1 databases lack three columns that version 2 added to existing tables."""
    for table, column in (("project", "test_command"), ("role", "eval_command"), ("task", "role_id")):
        cols = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}
        if column not in cols:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} TEXT")


def dumps(value) -> str:
    return json.dumps(value, sort_keys=True)


def next_id(conn: sqlite3.Connection, project_id: str, name: str) -> int:
    """Per-project counter, for T-n, A-nn and AP-n ids."""
    conn.execute(
        "INSERT INTO counter (project_id, name, value) VALUES (?, ?, 1) "
        "ON CONFLICT(project_id, name) DO UPDATE SET value = value + 1",
        (project_id, name),
    )
    return conn.execute(
        "SELECT value FROM counter WHERE project_id = ? AND name = ?", (project_id, name)
    ).fetchone()["value"]
