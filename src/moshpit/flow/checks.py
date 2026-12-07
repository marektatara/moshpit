"""Run the project's test command (and the role's eval command) in a task worktree and store the results."""

import subprocess
from pathlib import Path

from moshpit import audit, db
from moshpit.flow.discovery import publish
from moshpit.flow.gitio import head
from moshpit.gates.errors import GateError

TIMEOUT_S = 900
LOG_TAIL = 4000


def eval_command_for(conn, pid: str, task: dict) -> str | None:
    """The eval command of the task's role (agentic engineer), if the role sets one."""
    if not task.get("role_id"):
        return None
    row = conn.execute("SELECT eval_command FROM role WHERE project_id = ? AND id = ?", (pid, task["role_id"])).fetchone()
    return row["eval_command"] if row else None


def run_checks(conn, bus, project: dict, task: dict, data_dir: Path, *, timeout: int = TIMEOUT_S) -> list[dict]:
    """Run tests, then the eval if the role has one. Blocking: call it from a thread. Returns the stored results."""
    pid = project["id"]
    wt = task.get("worktree_path")
    if not wt or not Path(wt).is_dir():
        raise GateError(409, "NO_WORKTREE", f"task {task['id']} has no worktree")
    cmds = []
    if not project.get("test_command"):
        raise GateError(422, "NO_TEST_COMMAND", "the project has no test_command in project.yaml")
    cmds.append(("tests", project["test_command"]))
    ev = eval_command_for(conn, pid, task)
    if ev:
        cmds.append(("eval", ev))
    commit = head(wt)
    out = []
    for kind, cmd in cmds:
        try:
            r = subprocess.run(cmd, shell=True, cwd=wt, capture_output=True, text=True, timeout=timeout)
            outcome, code, text = ("pass" if r.returncode == 0 else "fail"), r.returncode, r.stdout + r.stderr
        except subprocess.TimeoutExpired as e:
            outcome, code, text = "error", None, f"timed out after {timeout}s\n{(e.stdout or b'').decode(errors='ignore')}"
        log = Path(data_dir) / "tests" / task["id"] / f"{db.now().replace(':', '')}-{kind}.log"
        log.parent.mkdir(parents=True, exist_ok=True)
        log.write_text(text)
        uid = db.new_uid()
        conn.execute("INSERT INTO test_result (project_id, uid, task_id, kind, command, commit_sha, outcome, exit_code,"
                     " log_ref, ran_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                     (pid, uid, task["id"], kind, cmd, commit, outcome, code, str(log), db.now()))
        audit.record(conn, pid, f"ran {kind}", "task", task["id"], {"outcome": outcome, "commit": commit},
                     actor_type="moshpit", actor_id="moshpit")
        conn.commit()
        out.append({"uid": uid, "kind": kind, "outcome": outcome, "exit_code": code, "log_tail": text[-LOG_TAIL:]})
        publish(bus, pid, "tests", task_id=task["id"], check=kind, outcome=outcome)
        if outcome != "pass":
            break  # no eval when the tests fail
    return out


def latest(conn, pid: str, task_id: str) -> dict[str, dict]:
    """Newest result per kind."""
    out: dict[str, dict] = {}
    for r in conn.execute("SELECT * FROM test_result WHERE project_id = ? AND task_id = ? ORDER BY rowid", (pid, task_id)):
        out[r["kind"]] = dict(r)
    return out


def failed_runs(conn, pid: str, task_id: str) -> int:
    return conn.execute("SELECT COUNT(*) AS n FROM test_result WHERE project_id = ? AND task_id = ? AND kind = 'tests'"
                        " AND outcome != 'pass'", (pid, task_id)).fetchone()["n"]


def passing(conn, project: dict, task: dict) -> tuple[bool, str]:
    """True when the latest results pass on the branch's current commit and the eval (if any) passed too."""
    pid = project["id"]
    res = latest(conn, pid, task["id"])
    need = ["tests"] + (["eval"] if eval_command_for(conn, pid, task) else [])
    cur = head(task["worktree_path"]) if task.get("worktree_path") else None
    for kind in need:
        r = res.get(kind)
        if not r:
            return False, f"no {kind} result yet"
        if r["outcome"] != "pass":
            return False, f"the latest {kind} run did not pass"
        if cur and r["commit_sha"] != cur:
            return False, f"the {kind} result is for an older commit; run it again"
    return True, ""
