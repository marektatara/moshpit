import sqlite3

import pytest

from moshpit import audit, db

TABLES = {
    "user", "project", "phase", "role", "agent", "rule_set", "gate_rule", "task", "run",
    "run_event", "approval", "audit_event", "usage_record", "brief_section", "design_comment",
    "schema_version", "counter",
}


def test_init_creates_all_tables_and_version(tmp_path):
    path = tmp_path / "m.db"
    db.init_db(path)
    conn = db.connect(path)
    names = {r["name"] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert TABLES <= names
    assert conn.execute("SELECT MAX(version) v FROM schema_version").fetchone()["v"] == db.SCHEMA_VERSION


def test_init_is_idempotent(tmp_path):
    path = tmp_path / "m.db"
    db.init_db(path)
    db.init_db(path)
    conn = db.connect(path)
    assert conn.execute("SELECT COUNT(*) c FROM schema_version").fetchone()["c"] == 1


def test_v2_database_is_migrated_to_v3(tmp_path):
    path = tmp_path / "old.db"
    conn = sqlite3.connect(path)
    conn.executescript("""
        CREATE TABLE schema_version (version INTEGER NOT NULL);
        INSERT INTO schema_version VALUES (2);
        CREATE TABLE project (id TEXT PRIMARY KEY, uid TEXT NOT NULL UNIQUE, name TEXT NOT NULL,
          repo_path TEXT NOT NULL, current_phase TEXT, test_command TEXT, created_at TEXT NOT NULL);
        CREATE TABLE design_version (project_id TEXT NOT NULL, version INTEGER NOT NULL,
          accepted INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL, PRIMARY KEY (project_id, version));
        CREATE TABLE brief_section (project_id TEXT NOT NULL, section TEXT NOT NULL CHECK (section IN ('vision')),
          uid TEXT NOT NULL UNIQUE, complete INTEGER NOT NULL DEFAULT 0, updated_at TEXT NOT NULL,
          created_at TEXT NOT NULL, PRIMARY KEY (project_id, section));
        INSERT INTO project VALUES ('p', 'u', 'P', '/r', 'intake', NULL, 't');
        INSERT INTO brief_section VALUES ('p', 'vision', 'u1', 1, 't', 't');
    """)
    conn.commit()
    conn.close()
    db.init_db(path)
    c = db.connect(path)
    assert c.execute("SELECT share FROM project").fetchone()["share"] == 1
    row = c.execute("SELECT * FROM brief_section").fetchone()
    assert row["section"] == "vision" and row["doc"] == "brief" and row["complete"] == 1
    c.execute("INSERT INTO brief_section (project_id, section, doc, uid, updated_at, created_at)"
              " VALUES ('p', 'goal', 'brief', 'u2', 't', 't')")  # the old section check is gone
    assert "feasibility" in {r["name"] for r in c.execute("PRAGMA table_info(design_version)")}
    assert c.execute("SELECT COUNT(*) n FROM discovery").fetchone()["n"] == 0


def test_newer_schema_is_refused(tmp_path):
    path = tmp_path / "m.db"
    db.init_db(path)
    conn = db.connect(path)
    conn.execute("INSERT INTO schema_version VALUES (99)")
    conn.commit()
    with pytest.raises(RuntimeError, match="newer"):
        db.init_db(path)


def test_audit_is_append_only(tmp_path):
    path = tmp_path / "m.db"
    db.init_db(path)
    conn = db.connect(path)
    audit.record(conn, None, "did", "thing", "X-1")
    conn.commit()
    with pytest.raises(sqlite3.DatabaseError):
        conn.execute("UPDATE audit_event SET action = 'x'")
    with pytest.raises(sqlite3.DatabaseError):
        conn.execute("DELETE FROM audit_event")


def test_uid_is_sortable_26_chars():
    a = db.new_uid()
    assert len(a) == 26
    import time
    time.sleep(0.01)
    assert db.new_uid() > a


def test_next_id_counts_per_project(tmp_path):
    path = tmp_path / "m.db"
    db.init_db(path)
    conn = db.connect(path)
    for p in ("a", "b"):
        conn.execute(
            "INSERT INTO project (id, uid, name, repo_path, created_at) VALUES (?,?,?,?,?)",
            (p, db.new_uid(), p, "/x", db.now()),
        )
    assert [db.next_id(conn, "a", "task") for _ in range(3)] == [1, 2, 3]
    assert db.next_id(conn, "b", "task") == 1
