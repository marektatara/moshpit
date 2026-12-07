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
