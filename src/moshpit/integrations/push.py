"""Guarded git push after a successful merge. A push problem never undoes the merge.

Guards: the `origin` URL must equal the configured remote, the branch must be on the allow list, and the
argv never has a force flag or a "+" refspec. moshpit never reads the ssh key; it only gives its path to ssh."""

import os
import shlex
import sqlite3
import subprocess
from pathlib import Path

from moshpit import audit
from moshpit.integrations import config

TIMEOUT_S = 120


class PushRefused(Exception):
    pass


def build_argv(branch: str) -> list[str]:
    """The one place that builds the push command (after `git -C <repo>`)."""
    ref = f"refs/heads/{branch}"
    argv = ["push", "origin", f"{ref}:{ref}"]
    for a in argv:
        if a in ("-f", "--force") or a.startswith("--force") or a.startswith("+") or ":+" in a:
            raise PushRefused(f"forbidden push argument: {a}")
    return argv


def _git(repo, *args, env=None):
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, env=env, timeout=TIMEOUT_S)


def push_after_merge(conn: sqlite3.Connection, bus, project: dict, merge_commit: str, *, actor_type: str,
                     actor_id: str) -> dict:
    """Push the project's main branch if integrations.yaml allows it. Never raises. Returns {outcome, ...}."""
    pid, repo, branch = project["id"], project["repo_path"], project["main_branch"]
    try:
        cfg = config.section(config.data_dir_of(conn), pid, "push")
        if not cfg:
            return {"outcome": "off"}
        return _push(conn, bus, pid, repo, branch, merge_commit, cfg, actor_type, actor_id)
    except Exception as e:  # the merge is done; report, do not raise
        return _report(conn, bus, pid, "push failed", {"error": f"{type(e).__name__}: {e}", "ref": branch},
                       actor_type, actor_id)


def _report(conn, bus, pid, action, detail, actor_type, actor_id) -> dict:
    """The human notice: an audit entry plus a bus event of kind "push" (the UI shows it)."""
    audit.record(conn, pid, action, "push", detail.get("ref", "-"), detail, actor_type=actor_type, actor_id=actor_id)
    conn.commit()
    outcome = {"pushed": "pushed", "push refused": "refused", "push failed": "failed"}[action]
    if bus:
        bus.publish({"project_id": pid, "run_id": None, "kind": "push", "outcome": outcome, **detail})
    return {"outcome": outcome, **detail}


def _push(conn, bus, pid, repo, branch, merge_commit, cfg, actor_type, actor_id) -> dict:
    remote = str(cfg.get("remote") or "")
    ref = f"refs/heads/{branch}"
    base = {"remote": remote, "ref": ref}

    def refuse(reason):
        return _report(conn, bus, pid, "push refused", {**base, "reason": reason}, actor_type, actor_id)

    allowed = cfg.get("branches") or []
    if not remote or not cfg.get("key"):
        return refuse("push config needs remote and key")
    if branch not in allowed:
        return refuse(f"branch '{branch}' is not in the allow list")
    # The push URLs after pushurl and insteadOf rewrites: every one must be the configured remote.
    url = _git(repo, "remote", "get-url", "--push", "--all", "origin")
    urls = [u.strip() for u in url.stdout.splitlines() if u.strip()] if url.returncode == 0 else []
    if not urls or any(u != remote for u in urls):
        return refuse(f"origin pushes to '{', '.join(urls) or 'not set'}', not the configured remote")
    try:
        argv = build_argv(branch)
    except PushRefused as e:
        return refuse(str(e))
    old = _git(repo, "rev-parse", "--verify", f"refs/remotes/origin/{branch}")
    old_sha = old.stdout.strip() if old.returncode == 0 else "none"
    key = str(Path(str(cfg["key"])).expanduser())
    env = {**os.environ, "GIT_SSH_COMMAND": f"ssh -i {shlex.quote(key)} -o IdentitiesOnly=yes", "GIT_TERMINAL_PROMPT": "0"}
    # Repo hooks never run here: this process is not sandboxed and its env names the deploy key.
    r = _git(repo, "-c", "core.hooksPath=/dev/null", *argv, env=env)
    detail = {**base, "old": old_sha, "new": merge_commit, "range": f"{old_sha[:8]}..{merge_commit[:8]}"}
    if r.returncode != 0:
        # No retry, no force: a rejected push (for example not a fast-forward) waits for a human.
        return _report(conn, bus, pid, "push failed", {**detail, "output": (r.stderr or r.stdout).strip()[-500:]},
                       actor_type, actor_id)
    return _report(conn, bus, pid, "pushed", detail, actor_type, actor_id)
