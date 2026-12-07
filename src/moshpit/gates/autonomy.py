"""Autonomy switch: supervised or autonomous, audited, written to gates.yaml and committed."""

import re
import subprocess
from pathlib import Path

from moshpit import audit
from moshpit.gates.errors import GateError

MODES = ("supervised", "autonomous")


def _commit_gates_file(repo: Path, autonomy: str) -> str | None:
    """Set `autonomy:` in .moshpit/gates.yaml and commit it. Returns the new commit, or None on failure."""
    f = repo / ".moshpit" / "gates.yaml"
    try:
        text = f.read_text()
        new, n = re.subn(r"^autonomy:.*$", f"autonomy: {autonomy}", text, count=1, flags=re.M)
        if not n:
            new = f"autonomy: {autonomy}\n{text}"
        if new != text:
            f.write_text(new)
        git = ["git", "-C", str(repo)]
        if subprocess.run([*git, "config", "user.email"], capture_output=True).returncode != 0:
            git += ["-c", "user.name=moshpit", "-c", "user.email=moshpit@localhost"]  # no identity set
        subprocess.run([*git, "add", ".moshpit/gates.yaml"], check=True, capture_output=True)
        subprocess.run([*git, "commit", "-q", "-m", f"moshpit: set autonomy to {autonomy}",
                        "--", ".moshpit/gates.yaml"], check=True, capture_output=True)
        return subprocess.run([*git, "rev-parse", "HEAD"], check=True, capture_output=True,
                              text=True).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return None


def set_autonomy(conn, bus, project_id: str, autonomy: str, *, actor_id: str) -> dict:
    if autonomy not in MODES:
        raise GateError(422, "UNKNOWN_AUTONOMY", f"autonomy must be one of {', '.join(MODES)}")
    p = conn.execute("SELECT * FROM project WHERE id = ?", (project_id,)).fetchone()
    if not p:
        raise GateError(404, "PROJECT_NOT_FOUND", f"project '{project_id}' not found")
    previous = p["autonomy"]
    if previous == autonomy:
        return {"autonomy": autonomy, "changed": False, "committed": False, "returned_to_human": []}
    commit = _commit_gates_file(Path(p["repo_path"]), autonomy)
    conn.execute("UPDATE project SET autonomy = ?, synced_commit = COALESCE(?, synced_commit) WHERE id = ?",
                 (autonomy, commit, project_id))
    returned: list[str] = []
    if autonomy == "supervised":
        # Open decisions that only went to the lead because of autonomy go back to the human inbox.
        rows = conn.execute("SELECT id FROM approval WHERE project_id = ? AND status = 'open' AND mode = 'lead'"
                            " AND configured_mode != 'lead'", (project_id,)).fetchall()
        returned = [r["id"] for r in rows]
        for aid in returned:
            conn.execute("UPDATE approval SET mode = 'human' WHERE project_id = ? AND id = ?", (project_id, aid))
            audit.record(conn, project_id, "returned approval to human", "approval", aid,
                         {"reason": "autonomy set to supervised"}, actor_type="moshpit", actor_id="moshpit")
    audit.record(conn, project_id, "changed autonomy", "project", project_id,
                 {"from": previous, "to": autonomy, "commit": commit, "returned_to_human": returned},
                 actor_id=actor_id)
    conn.commit()
    if bus:
        bus.publish({"project_id": project_id, "run_id": None, "kind": "project", "autonomy": autonomy})
    return {"autonomy": autonomy, "changed": True, "committed": commit is not None,
            "returned_to_human": returned}
