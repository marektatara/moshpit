"""Test setup for the project flow: the real app with a fake SDK client, and scripted agents.

A scripted agent is a function `fn(client, text, tools)`. It is picked by the role named in the system
prompt ("You are the analyst on this project"). `tools` is the moshpit tools object of the run, so a
script calls `await tools.brief_update(...)` like the model would call the MCP tool.
"""

import re
import subprocess
import time
from pathlib import Path

from fastapi.testclient import TestClient

from moshpit.api import create_app
from moshpit.gates.client import EngineGate
from moshpit.runs import manager as manager_mod
from moshpit.runs.manager import RunManager
from moshpit.template import write_template
from tests.conftest import run_git
from tests.fakes import FakeSDK, init_msg, result_msg, text_msg
from tests.run_env import OkAdapter

CHECK_PY = "import add\nassert add.add(1, 2) == 3\nprint('ok')\n"
GOOD_ADD = "def add(a, b):\n    return a + b\n"
BAD_ADD = "def add(a, b):\n    return a - b\n"

PLAN = {"milestones": [{"id": "M1", "name": "Core", "items": [
    {"id": "R-1", "title": "Add function", "spec": "Context: a toy.\n\n1. add(1, 2) returns 3.\n2. add(0, 0) returns 0.",
     "tasks": [{"title": "Implement add()", "description": "Write add.py.", "role": "backend-dev"}]},
]}]}


def tools_of(client):
    return client.options.mcp_servers["moshpit"]["tools"]


def role_of(client) -> str:
    m = re.search(r"You are the (.+?) on this project", client.options.system_prompt["append"])
    name = m.group(1).replace(" ", "-") if m else "?"
    return {"backend-developer": "backend-dev", "frontend-developer": "frontend-dev"}.get(name, name)


class Script:
    """Fake agents. Set `script.on['analyst'] = fn`. Every call is kept in `script.calls`."""

    def __init__(self, sdk: FakeSDK):
        self.on: dict = {}
        self.calls: list[tuple] = []
        sdk.behavior = self.behavior

    async def behavior(self, client, text):
        yield init_msg()
        role = role_of(client)
        self.calls.append((role, text))
        fn = self.on.get(role)
        if fn:
            await fn(client, text, tools_of(client))
        yield text_msg(f"{role} here")
        yield result_msg()


def commit_in(path, files: dict[str, str], message="work"):
    for name, body in files.items():
        (Path(path) / name).write_text(body)
    run_git(path, "add", ".")
    run_git(path, "commit", "-q", "-m", message)


def builder(files: dict[str, str]):
    """A builder that writes files in its worktree, commits and reports done."""
    async def fn(client, text, tools):
        if text.startswith("Task"):
            commit_in(client.options.cwd, files)
            await tools.done("implemented", [])
    return fn


async def noop(client, text, tools):
    return None


def make_project(repo: Path, eval_command: str | None = None, test_command: str = "python3 check.py") -> None:
    """The default template plus a test command, a check script and (optionally) an eval for the agentic engineer."""
    write_template(repo, "Demo", "demo")
    p = repo / ".moshpit" / "project.yaml"
    p.write_text(p.read_text() + f"test_command: {test_command}\n")
    if eval_command:
        r = repo / ".moshpit" / "roles" / "agentic-engineer.md"
        r.write_text(r.read_text().replace("mcp_servers: []", f"mcp_servers: []\neval_command: {eval_command}", 1))
    (repo / "check.py").write_text(CHECK_PY)
    run_git(repo, "add", ".")
    run_git(repo, "commit", "-q", "-m", "toy project")


class Flow:
    """HTTP helpers on top of a TestClient."""

    def __init__(self, c: TestClient, sdk: FakeSDK, script: Script, repo: Path):
        self.c, self.sdk, self.script, self.repo = c, sdk, script, repo
        self.p = "/v1/projects/demo"

    def get(self, path, **kw):
        return self.c.get(self.p + path, **kw)

    def post(self, path, json=None, **kw):
        return self.c.post(self.p + path, json=json, **kw)

    def ok(self, r, status=None):
        assert r.status_code == (status or r.status_code) and r.status_code < 300, r.text
        return r.json()

    def until(self, cond, what="condition", tries=300):
        last = None
        for _ in range(tries):
            last = cond()
            if last:
                return last
            time.sleep(0.02)
        raise AssertionError(f"timed out: {what}")

    def phase(self):
        return {x["id"]: x["status"] for x in self.get("").json()["phases"]}

    def approvals(self, gate=None, status="open"):
        items = self.get("/approvals", params={"status": status}).json()["items"]
        return [a for a in items if gate in (None, a["gate"])]

    def decide(self, approval_id, outcome="approve", **kw):
        return self.post(f"/approvals/{approval_id}/decide", {"outcome": outcome, **kw})

    def task(self, tid):
        return next(t for t in self.get("/tasks").json()["items"] if t["id"] == tid)

    def run_idle(self, run_id):
        r = self.get(f"/runs/{run_id}").json()
        return r["status"] != "running" or r["state"] in ("waiting",) or any(e["kind"] == "turn_end" for e in r["events"])

    def sql(self, query, *args):
        with self.c.app.state.flow.conn() as c:
            return [dict(r) for r in c.execute(query, args)]

    def git(self, *args):
        return run_git(self.repo, *args)

    # flow steps, each leaves the project at the start of the next phase ---------------------------

    def sign_intake(self):
        self.script.on["analyst"] = _intake_script
        self.ok(self.post("/intake/messages", {"text": "A tiny add function."}), 202)
        self.until(lambda: self.get("/brief").json()["required_complete"] == 5, "brief complete")
        a = self.ok(self.post("/brief/sign"), 201)["approval"]
        self.ok(self.decide(a["id"]))
        assert self.phase()["design"] == "active"

    def approve_design(self):
        self.script.on["designer"] = _designer_script
        self.ok(self.post("/design/start"), 201)
        self.until(lambda: self.get("/design").json()["versions"], "design v1")
        self.until(lambda: self.get("/design").json()["versions"][0]["screens"], "screen saved")
        a = self.ok(self.post("/design/approve"), 201)["approval"]
        self.ok(self.decide(a["id"]))
        assert self.phase()["build"] == "active"

    def plan_and_approve_specs(self, plan=PLAN):
        async def planner(client, text, tools):
            await tools.plan_write(plan)
        self.script.on["planner"] = planner
        self.ok(self.post("/planning/start"), 201)
        ids = self.until(lambda: [a["id"] for a in self.approvals("spec")], "spec gates")
        for aid in ids:
            self.ok(self.decide(aid))
        return [t["id"] for t in self.get("/tasks").json()["items"]]

    def wait_task(self, tid, status):
        return self.until(lambda: self.task(tid)["status"] == status and self.task(tid), f"{tid} {status}")


async def _intake_script(client, text, tools):
    if text.startswith("Intake for project"):
        await tools.brief_update("vision", "Add two numbers.", True)
        await tools.brief_update("users", "Developers.", True)
        await tools.brief_update("scope", "One function, add().", True)
        await tools.brief_update("constraints", "Python only.", True)
        await tools.brief_update("acceptance", "1. add(1, 2) returns 3.", True)


MOCKUP = "<html><body style='font-family:sans-serif'><h1>Calculator</h1><button>Add</button></body></html>"


async def _designer_script(client, text, tools):
    if text.startswith("Design for project"):
        await tools.design_write("home", MOCKUP, "Home")


def make_api(tmp_path, repo, monkeypatch, *, eval_command=None, auto_review=True, **flow_kw):
    """Returns (TestClient context manager, Flow). Use `with` on the first."""
    monkeypatch.setattr(manager_mod, "build_server",
                        lambda tools, lead=False, role_id=None: {"type": "sdk", "name": "moshpit", "tools": tools})
    make_project(repo, eval_command)
    app = create_app(tmp_path / "api.db")
    sdk = FakeSDK()
    app.state.runs = RunManager(app.state.db_path, app.state.bus, OkAdapter(sdk), EngineGate(app.state.db_path, app.state.bus),
                                tmp_path / "data", auth_check=False, idle_nudge=False)
    app.state.flow.auto_review = auto_review
    for k, v in flow_kw.items():
        setattr(app.state.flow, k, v)
    app.state.runs.flow = app.state.flow
    script = Script(sdk)
    client = TestClient(app)
    return client, Flow(client, sdk, script, repo)
