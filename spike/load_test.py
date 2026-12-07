"""30-agent load test on one Team seat (approved by Marek, 2026-12-07).

32 tiny Haiku tasks on 32 backend agents, limit 30 at once: 30 run, 2 queue on the limit.
Samples the seat meter and the queue every 2 s. Writes results to the out dir.
Run: uv run --project <code repo> python load_test.py <out dir>
"""

import asyncio
import json
import sys
import time
from pathlib import Path
import subprocess

from moshpit import db
from moshpit.events import EventBus
from moshpit.runs.manager import RunManager
from moshpit.sync import sync_project
from moshpit.template import write_template
from moshpit.workers.base import Decision
from moshpit.workers.claude import ClaudeAdapter

N = 32
OUT = Path(sys.argv[1])
TASK = ("Do exactly this and nothing else. 1) Use the Write tool to create the file note.txt with "
        "the text 'hi'. 2) Call moshpit_done with the summary 'wrote note.txt'. Do not read files.")


class AllowGate:
    def __init__(self):
        self.calls = 0

    async def request_decision(self, gate_point, role, action, context):
        self.calls += 1
        return Decision(True)

    async def decide(self, *a, **k):
        raise RuntimeError("not used")

    async def escalate(self, *a, **k):
        raise RuntimeError("not used")


def make_repo() -> Path:
    repo = OUT / "repo"
    repo.mkdir(parents=True)
    (repo / "README.md").write_text("# load test\n")
    for cmd in (["git", "init", "-q", "-b", "main"], ["git", "add", "-A"],
                ["git", "-c", "user.name=moshpit", "-c", "user.email=moshpit@localhost",
                 "commit", "-q", "-m", "init"]):
        subprocess.run(cmd, cwd=repo, check=True)
    write_template(repo, "Load", "load")
    agents = repo / ".moshpit" / "agents"
    for i in range(12, 12 + N):
        (agents / f"A-{i:02d}.md").write_text(
            f"---\nid: A-{i:02d}\nstage_name: Load Tester {i}\nrole: backend-dev\nstatus: active\n"
            f"created_by: moshpit\nsetup: {{}}\navatar:\n  seed: {i}\n---\n")
    return repo


async def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    repo = make_repo()
    path = OUT / "load.db"
    db.init_db(path)
    conn = db.connect(path)
    sync_project(conn, repo)
    agent_ids = [f"A-{i:02d}" for i in range(12, 12 + N)]
    setup = json.dumps({"model": "haiku", "tools": {"allow": ["Write"], "deny": []},
                        "budget": {"usd_per_task": 0.5, "max_turns": 6}})
    for n, aid in enumerate(agent_ids, 1):
        conn.execute("UPDATE agent SET setup = ? WHERE project_id = 'load' AND id = ?", (setup, aid))
        conn.execute("INSERT INTO task (project_id, id, uid, phase_id, title, description, status, branch,"
                     " created_by, created_at) VALUES ('load', ?, ?, 'build', 'Write a note', ?, 'ready', ?, 't', ?)",
                     (f"T-{n}", f"u{n}", TASK, f"task/T-{n}", db.now()))
    conn.execute("UPDATE project SET current_phase = 'build' WHERE id = 'load'")
    conn.commit()

    gate = AllowGate()
    mgr = RunManager(path, EventBus(), ClaudeAdapter(), gate, OUT / "data")
    samples = []
    t0 = time.time()
    started = await asyncio.gather(*(mgr.start_run("load", aid, f"T-{n}")
                                     for n, aid in enumerate(agent_ids, 1)), return_exceptions=True)
    start_states = [s.get("state") if isinstance(s, dict) else repr(s) for s in started]

    def run_ids():
        return [f"{aid}.1" for aid in agent_ids]

    max_queue = 0
    for _ in range(450):  # up to 15 minutes
        await asyncio.sleep(2)
        q = len(mgr.queued())
        max_queue = max(max_queue, q)
        statuses = []
        for rid in run_ids():
            try:
                statuses.append(mgr.get_run("load", rid)["status"])
            except Exception:
                statuses.append("none")
        running = sum(s == "running" for s in statuses)
        samples.append({"t": round(time.time() - t0, 1), "queued": q, "running": running,
                        "meter": mgr.meter()})
        if all(s not in ("running", "queued", "none") for s in statuses) and q == 0:
            break
    await mgr.stop_all()
    runs = [mgr.get_run("load", rid) for rid in run_ids()]
    rate_events = [e for r in runs for e in r.get("events", []) if e["kind"] == "rate_limit"]
    summary = {
        "agents": N, "limit": 30, "wall_s": round(time.time() - t0, 1),
        "start_states": {s: start_states.count(s) for s in set(start_states)},
        "max_queue": max_queue,
        "finished": sum(r["status"] == "finished" for r in runs),
        "exit_reasons": {k: sum(r["exit_reason"] == k for r in runs) for k in {r["exit_reason"] for r in runs}},
        "gate_calls": gate.calls,
        "cost_estimate_usd": round(sum((r["cost_estimate_usd_micro"] or 0) for r in runs) / 1e6, 4),
        "rate_limit_statuses": sorted({json.dumps(e["payload"].get("status")) for e in rate_events}),
        "meter_first": next((s["meter"] for s in samples if s["meter"]), None),
        "meter_last": samples[-1]["meter"] if samples else None,
    }
    (OUT / "samples.json").write_text(json.dumps(samples, indent=1, default=str))
    (OUT / "summary.json").write_text(json.dumps(summary, indent=2, default=str))
    print(json.dumps(summary, indent=2, default=str))


if __name__ == "__main__":  # never on import (pytest collects spike/ otherwise)
    asyncio.run(main())
