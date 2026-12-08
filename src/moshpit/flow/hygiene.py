"""Merge hygiene (D-30, L-33): what a branch must not bring into main, whatever the reviewer saw.

Blockers: AI attribution in commit messages, committed bytecode, and absolute home paths in added lines.
Dependency files are not blockers; they make the merge a human-only decision (D-29).
"""

import re
import subprocess
from pathlib import Path

from moshpit.flow.deps import is_dep_file

ATTRIBUTION = re.compile(
    r"^\s*(co-authored-by:.*(claude|anthropic|openai|chatgpt|gpt-|copilot|gemini|cursor|codeium|\bai\b)"
    r"|.*generated (with|by) .*(claude|ai\b|copilot|chatgpt)|.*claude\.ai/code)", re.I | re.M)
BYTECODE = re.compile(r"(^|/)__pycache__/|\.py[co]$|\.class$")
HOME = re.compile(r"(/home/[a-z_][a-z0-9_.-]*/|/Users/[A-Za-z][A-Za-z0-9_.-]*/|[A-Z]:\\Users\\[^\\]+\\)")


def _git(repo: str, *args: str) -> str:
    return subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True, check=True).stdout


def scan(repo: str, base: str, branch: str) -> dict:
    """{blockers: [str], dependency_files: [str]} for the commits and files of branch that base lacks."""
    blockers: list[str] = []
    for block in _git(repo, "log", "--format=%h%x00%B%x01", f"{base}..{branch}").split("\x01"):
        if "\x00" not in block:
            continue
        sha, body = block.strip().split("\x00", 1)
        m = ATTRIBUTION.search(body)
        if m:
            blockers.append(f"commit {sha} has AI attribution: {m.group(0).strip()[:120]}")
    files = [f for f in _git(repo, "diff", "--name-only", "--diff-filter=AMR", f"{base}...{branch}").splitlines() if f]
    blockers += [f"build output committed: {f}" for f in files if BYTECODE.search(f)]
    path = None
    for line in _git(repo, "diff", "-U0", "--no-color", f"{base}...{branch}").splitlines():
        if line.startswith("+++ "):
            path = line[6:] if line.startswith("+++ b/") else None
        elif line.startswith("+") and path and HOME.search(line):
            blockers.append(f"absolute home path in {path}: {line[1:].strip()[:120]}")
    return {"blockers": blockers[:50], "dependency_files": [f for f in files if is_dep_file(f)]}


def message(found: dict) -> str:
    return "; ".join(found["blockers"][:10]) + (f" (and {len(found['blockers']) - 10} more)"
                                                if len(found["blockers"]) > 10 else "")


__all__ = ["scan", "message", "Path"]


def outside_owns(repo: str, base: str, branch: str, owns: list[str]) -> list[str]:
    """L-54: files the branch changes that the task does not own (a file, or a file inside an owned folder). Empty
    when the task has no owns list (older plans)."""
    owned = [o.strip().strip("/").removeprefix("./") for o in owns if o.strip()]
    if not owned:
        return []
    files = [f for f in _git(repo, "diff", "--name-only", f"{base}...{branch}").splitlines() if f]
    return [f for f in files if not any(f == o or f.startswith(o + "/") for o in owned)]
