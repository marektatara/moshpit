"""SQLite access: connection factory, schema at startup, small helpers."""

import json
import re
import os
import secrets
import sqlite3
import time
from datetime import datetime, timezone
from importlib import resources
from pathlib import Path

SCHEMA_VERSION = 5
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
    conn = sqlite3.connect(str(path), timeout=10, check_same_thread=False)  # one connection per request, but FastAPI may hop threads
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
            schema = resources.files("moshpit").joinpath("schema.sql").read_text()
            conn.executescript(schema)
            _add_columns(conn)
            _widen_gates(conn, schema)
            conn.execute("INSERT INTO schema_version (version) VALUES (?)", (SCHEMA_VERSION,))
            conn.commit()
    finally:
        conn.close()


def _add_columns(conn: sqlite3.Connection) -> None:
    """Bring older databases up to the current tables. v2 added three columns; v3 adds project.share,
    design_version.feasibility, and brief_section.doc (the section check is gone, so it is rebuilt)."""
    cols = lambda t: {r["name"] for r in conn.execute(f"PRAGMA table_info({t})")}  # noqa: E731
    for table, column, decl in (("project", "test_command", "TEXT"), ("role", "eval_command", "TEXT"),
                                ("task", "role_id", "TEXT"), ("project", "share", "REAL NOT NULL DEFAULT 1"),
                                ("design_version", "feasibility", "TEXT")):
        if column not in cols(table):
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {decl}")
    if "doc" not in cols("brief_section"):
        conn.executescript("""
            ALTER TABLE brief_section RENAME TO brief_section_v2;
            CREATE TABLE brief_section (
              project_id TEXT NOT NULL REFERENCES project(id),
              section TEXT NOT NULL,
              doc TEXT NOT NULL DEFAULT 'brief' CHECK (doc IN ('brief','architecture')),
              uid TEXT NOT NULL UNIQUE,
              complete INTEGER NOT NULL DEFAULT 0,
              updated_at TEXT NOT NULL,
              created_at TEXT NOT NULL,
              PRIMARY KEY (project_id, section)
            );
            INSERT INTO brief_section (project_id, section, uid, complete, updated_at, created_at)
              SELECT project_id, section, uid, complete, updated_at, created_at FROM brief_section_v2;
            DROP TABLE brief_section_v2;
        """)


def _widen_gates(conn: sqlite3.Connection, schema: str) -> None:
    """v4 adds the gate types question and proposal. SQLite cannot change a CHECK, so approval and
    gate_rule are rebuilt from schema.sql when their CHECK lacks them. Rows are kept."""
    for table in ("approval", "gate_rule"):
        sql = conn.execute("SELECT sql FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)).fetchone()[0]
        if "'question'" in sql:
            continue
        create = re.search(rf"CREATE TABLE IF NOT EXISTS {table} \(.*?\n\);", schema, re.S).group(0)
        cols = ", ".join(r["name"] for r in conn.execute(f"PRAGMA table_info({table})"))
        conn.executescript(f"ALTER TABLE {table} RENAME TO {table}_v3;\n{create}\n"
                           f"INSERT INTO {table} ({cols}) SELECT {cols} FROM {table}_v3;\nDROP TABLE {table}_v3;")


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
