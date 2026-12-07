"""Read <data dir>/integrations.yaml. It lives outside the project repos on purpose: agents can change
repo files through merged work, so they must not be able to change where code is pushed.

The file is read at use time, so a change needs no restart. A missing file, project or key means the
feature is off."""

import sqlite3
from pathlib import Path

import yaml

FILE = "integrations.yaml"


def data_dir_of(conn: sqlite3.Connection) -> Path | None:
    """The folder of the database file behind `conn` (the moshpit data dir)."""
    for row in conn.execute("PRAGMA database_list"):
        if row[1] == "main" and row[2]:
            return Path(row[2]).parent
    return None


def load(data_dir: Path | str | None) -> dict:
    if not data_dir:
        return {}
    path = Path(data_dir) / FILE
    try:
        doc = yaml.safe_load(path.read_text())
    except (OSError, yaml.YAMLError):
        return {}
    return doc if isinstance(doc, dict) else {}


def section(data_dir: Path | str | None, project_id: str, key: str) -> dict | None:
    proj = load(data_dir).get(project_id)
    val = proj.get(key) if isinstance(proj, dict) else None
    return val if isinstance(val, dict) and val else None
