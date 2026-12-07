"""Intake: the brief. Sections live in .moshpit/brief/brief.md, flags in table brief_section.

Attachments go to .moshpit/brief/material/ with safe names and a size limit.
"""

import re
import sqlite3
from pathlib import Path

from moshpit import audit, db
from moshpit.flow.gitio import commit_paths
from moshpit.gates.errors import GateError

SECTIONS = {
    "vision": "Vision",
    "users": "Users",
    "scope": "Scope",
    "non_goals": "Non-goals",
    "constraints": "Constraints",
    "acceptance": "Acceptance criteria",
    "open_questions": "Open questions",
}
REQUIRED = ("vision", "users", "scope", "constraints", "acceptance")  # the intake checklist
MAX_ATTACHMENT = 10 * 1024 * 1024
MAX_SECTION_CHARS = 20_000
_BY_TITLE = {v: k for k, v in SECTIONS.items()}


def publish(bus, project_id: str, kind: str, **data) -> None:
    """A project event for the UI (SSE event name = kind)."""
    if bus:
        bus.publish({"project_id": project_id, "run_id": None, "kind": kind, **data})


def brief_dir(repo: Path | str) -> Path:
    return Path(repo) / ".moshpit" / "brief"


def read_sections(repo: Path | str) -> dict[str, str]:
    path = brief_dir(repo) / "brief.md"
    out: dict[str, str] = {}
    if not path.exists():
        return out
    for block in re.split(r"^## ", path.read_text(), flags=re.M)[1:]:
        title, _, body = block.partition("\n")
        if title.strip() in _BY_TITLE:
            out[_BY_TITLE[title.strip()]] = body.strip()
    return out


def _write_brief(repo: Path, sections: dict[str, str]) -> None:
    d = brief_dir(repo)
    d.mkdir(parents=True, exist_ok=True)
    parts = ["# Brief\n"]
    for key, title in SECTIONS.items():
        if key in sections:
            parts.append(f"## {title}\n\n{sections[key].strip()}\n")
    (d / "brief.md").write_text("\n".join(parts))


def update_section(conn: sqlite3.Connection, bus, project: dict, section: str, text: str | None = None,
                   complete: bool | None = None, *, actor_type: str, actor_id: str) -> dict:
    """Write a section (text), set its completeness flag, or both. Commits to the project repo."""
    if section not in SECTIONS:
        raise GateError(422, "UNKNOWN_SECTION", f"unknown brief section '{section}'; use one of {', '.join(SECTIONS)}")
    if text is None and complete is None:
        raise GateError(422, "NOTHING_TO_UPDATE", "give text, complete, or both")
    if text is not None and (not text.strip() or len(text) > MAX_SECTION_CHARS):
        raise GateError(422, "BAD_SECTION_TEXT", f"text must not be empty or longer than {MAX_SECTION_CHARS} characters")
    pid, repo = project["id"], Path(project["repo_path"])
    sections = read_sections(repo)
    if text is not None:
        sections[section] = text.strip()
        _write_brief(repo, sections)
    if section not in sections:
        raise GateError(409, "SECTION_EMPTY", f"section '{section}' has no text yet")
    ts = db.now()
    row = conn.execute("SELECT complete FROM brief_section WHERE project_id = ? AND section = ?",
                       (pid, section)).fetchone()
    flag = int(complete) if complete is not None else (row["complete"] if row else 0)
    conn.execute(
        "INSERT INTO brief_section (project_id, section, uid, complete, updated_at, created_at)"
        " VALUES (?,?,?,?,?,?) ON CONFLICT(project_id, section) DO UPDATE SET complete = excluded.complete,"
        " updated_at = excluded.updated_at", (pid, section, db.new_uid(), flag, ts, ts))
    commit = commit_paths(repo, [".moshpit/brief/brief.md"], f"Update brief: {SECTIONS[section]}") if text is not None else None
    audit.record(conn, pid, "updated brief section", "brief", section,
                 {"complete": bool(flag), "text_changed": text is not None, "commit": commit},
                 actor_type=actor_type, actor_id=actor_id)
    conn.commit()
    publish(bus, pid, "brief", section=section, complete=bool(flag))
    return get_brief(conn, project)


def list_material(repo: Path | str) -> list[dict]:
    d = brief_dir(repo) / "material"
    if not d.is_dir():
        return []
    return [{"name": f.name, "size": f.stat().st_size} for f in sorted(d.iterdir()) if f.is_file()]


def get_brief(conn: sqlite3.Connection, project: dict) -> dict:
    texts = read_sections(project["repo_path"])
    flags = {r["section"]: r for r in conn.execute(
        "SELECT * FROM brief_section WHERE project_id = ?", (project["id"],))}
    items = [{"section": k, "title": t, "text": texts.get(k, ""), "complete": bool(flags[k]["complete"]) if k in flags else False,
              "required": k in REQUIRED, "updated_at": flags[k]["updated_at"] if k in flags else None}
             for k, t in SECTIONS.items()]
    done = sum(1 for i in items if i["required"] and i["complete"])
    return {"sections": items, "required_total": len(REQUIRED), "required_complete": done,
            "material": list_material(project["repo_path"]),
            "signable": bool(texts.get("vision"))}


def safe_name(raw: str) -> str:
    """Base name only, letters digits dot dash underscore space, no leading dot, at most 100 characters."""
    name = re.split(r"[\\/]", raw or "")[-1].strip()
    name = re.sub(r"[^A-Za-z0-9._ -]", "_", name).lstrip(". ")
    if not name:
        raise GateError(422, "BAD_FILE_NAME", "the file name is empty or not allowed")
    if len(name) > 100:
        stem, dot, ext = name.rpartition(".")
        name = (stem[:90] + dot + ext[:9]) if dot else name[:100]
    return name


def save_material(project: dict, filename: str, data: bytes) -> dict:
    if len(data) > MAX_ATTACHMENT:
        raise GateError(413, "FILE_TOO_LARGE", f"attachments are limited to {MAX_ATTACHMENT // (1024 * 1024)} MB")
    if not data:
        raise GateError(422, "EMPTY_FILE", "the file is empty")
    d = (brief_dir(project["repo_path"]) / "material")
    d.mkdir(parents=True, exist_ok=True)
    name = safe_name(filename)
    target = d / name
    n = 1
    while target.exists():  # never overwrite an earlier attachment
        n += 1
        stem, dot, ext = name.rpartition(".")
        target = d / (f"{stem}-{n}.{ext}" if dot else f"{name}-{n}")
    if target.resolve().parent != d.resolve():
        raise GateError(422, "BAD_FILE_NAME", "the file name is not allowed")
    target.write_bytes(data)
    return {"name": target.name, "size": len(data), "path": f".moshpit/brief/material/{target.name}"}
