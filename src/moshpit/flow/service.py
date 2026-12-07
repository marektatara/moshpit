"""The project flow, orchestrated: Intake chat, Design rounds, Build (plan, assign, checks, review, merge).

`FlowService` is on `app.state.flow` and on `RunManager.flow` (the worker tools call it).
Rules of thumb: state changes go through the existing gates; every change writes an audit event and
publishes a bus event (kinds brief, design, plan, tests, review, merge, task, approval).
"""

import asyncio
import contextlib
import json
import sqlite3
from pathlib import Path
from typing import Callable

import anyio

from moshpit import audit, db
from moshpit.events import append_run_event
from moshpit.flow import brief, checks, design, merge, plan
from moshpit.flow.brief import publish
from moshpit.flow.gitio import commit_paths, git
from moshpit.gates import approvals, tasks
from moshpit.gates.errors import GateError
from moshpit.runs.manager import RunError

MAX_TEST_FAILURES = 3
DEFAULT_ROLE = plan.DEFAULT_ROLE


class FlowService:
    def __init__(self, db_path: Path | str, bus, get_mgr: Callable, actor: str = "local", *,
                 auto_review: bool = True, max_test_failures: int = MAX_TEST_FAILURES, check_timeout: int = checks.TIMEOUT_S,
                 wait_run_s: float = 60.0):
        """auto_review: when a builder reports done, run the checks and start the reviewer by itself."""
        self.db_path, self.bus, self.get_mgr, self.actor = Path(db_path), bus, get_mgr, actor
        self.auto_review, self.max_test_failures, self.check_timeout = auto_review, max_test_failures, check_timeout
        self.wait_run_s = wait_run_s
        self.background: set[asyncio.Task] = set()

    # helpers ---------------------------------------------------------------------------------

    @contextlib.contextmanager
    def conn(self):
        c = db.connect(self.db_path)
        try:
            yield c
        finally:
            c.close()

    @staticmethod
    def project(c, pid: str) -> dict:
        row = c.execute("SELECT * FROM project WHERE id = ?", (pid,)).fetchone()
        if not row:
            raise GateError(404, "PROJECT_NOT_FOUND", f"project '{pid}' not found")
        return dict(row)

    @staticmethod
    def require_phase(project: dict, phase: str) -> None:
        if project["current_phase"] != phase:
            raise GateError(409, "WRONG_PHASE", f"the project is in phase '{project['current_phase']}', not '{phase}'")

    def _spawn(self, coro) -> None:
        t = asyncio.create_task(coro)
        self.background.add(t)
        t.add_done_callback(self.background.discard)

    def pick_agent(self, c, pid: str, role: str) -> str:
        """A free active agent of the role."""
        mgr = self.get_mgr()
        ids = [r["id"] for r in c.execute("SELECT id FROM agent WHERE project_id = ? AND role_id = ? AND def_status = 'active'"
                                          " ORDER BY id", (pid, role))]
        if not ids:
            raise GateError(409, "NO_AGENT", f"the project has no active agent with role '{role}'")
        busy = {v.agent_id for (p, _), v in mgr.live.items() if p == pid} | {e.agent_id for e in mgr.queue if e.project_id == pid}
        free = [i for i in ids if i not in busy]
        if not free:
            raise GateError(409, "AGENT_BUSY", f"all agents with role '{role}' are busy")
        return free[0]

    def live_run(self, pid: str, role: str) -> str | None:
        mgr = self.get_mgr()
        for (p, rid), v in mgr.live.items():
            if p == pid and v.role_id == role and v.handle:
                return rid
        return None

    async def _start(self, pid: str, role: str, prompt: str) -> dict:
        with self.conn() as c:
            agent = self.pick_agent(c, pid, role)
        try:
            return await self.get_mgr().start_phase_run(pid, agent, prompt, actor_id=self.actor)
        except RunError as e:
            raise GateError(e.status, e.code, e.message)

    async def _wait_run_end(self, pid: str, run_id: str) -> None:
        mgr = self.get_mgr()
        loop = asyncio.get_running_loop()
        end = loop.time() + self.wait_run_s
        while (pid, run_id) in mgr.live and loop.time() < end:
            await asyncio.sleep(0.02)

    # Intake ----------------------------------------------------------------------------------

    def intake_prompt(self, c, project: dict, text: str | None) -> str:
        b = brief.get_brief(c, project)
        lines = [f"Intake for project '{project['name']}'. You are the analyst. The brief is written to "
                 "the project through moshpit_brief_update (never edit files).", "", "Brief so far:"]
        for s in b["sections"]:
            lines.append(f"- {s['title']} ({'complete' if s['complete'] else 'open'}): {s['text'][:300] or 'empty'}")
        if b["material"]:
            lines += ["", "Material the human attached (read it with Read):"] + [
                f"- {Path(project['repo_path']) / '.moshpit/brief/material' / m['name']}" for m in b["material"]]
        if text:
            lines += ["", f"The human says: {text}"]
        return "\n".join(lines)

    def _human_event(self, c, pid: str, run_id: str, **payload) -> None:
        append_run_event(c, self.bus, pid, run_id, "system", {"event": "human_message", **payload})

    async def intake_message(self, pid: str, text: str) -> dict:
        """A human chat message for the analyst. Starts the analyst run on the first message."""
        with self.conn() as c:
            p = self.project(c, pid)
            self.require_phase(p, "intake")
            live = self.live_run(pid, "analyst")
            if not live:
                prompt = self.intake_prompt(c, p, text)
        if live:
            try:
                await self.get_mgr().send_message(pid, live, text)
            except RunError as e:
                raise GateError(e.status, e.code, e.message)
            run_id = live
        else:
            run_id = (await self._start(pid, "analyst", prompt))["id"]
        with self.conn() as c:
            self._human_event(c, pid, run_id, text=text)
            audit.record(c, pid, "sent intake message", "run", run_id, {"chars": len(text)}, actor_id=self.actor)
            c.commit()
        return {"run_id": run_id, "started": not live}

    async def attached(self, pid: str, info: dict) -> None:
        """Tell the analyst about a new attachment (best effort) and log it in the chat."""
        run = self.live_run(pid, "analyst")
        if not run:
            return
        with self.conn() as c:
            self._human_event(c, pid, run, attachment=info["name"], text=f"attached {info['name']}")
        with contextlib.suppress(RunError):
            await self.get_mgr().send_message(pid, run, f"The human attached a file: {info['path']}")

    def chat(self, c, pid: str, role: str = "analyst", limit: int = 200) -> dict:
        rows = c.execute(
            "SELECT e.run_id, e.seq, e.ts, e.kind, e.payload FROM run_event e JOIN run r ON r.project_id = e.project_id"
            " AND r.id = e.run_id JOIN agent a ON a.project_id = r.project_id AND a.id = r.agent_id"
            " WHERE e.project_id = ? AND a.role_id = ? AND e.kind IN ('assistant', 'question', 'system')"
            " ORDER BY e.rowid", (pid, role)).fetchall()
        items = []
        for r in rows:
            d = json.loads(r["payload"])
            base = {"id": f"{r['run_id']}:{r['seq']}", "run_id": r["run_id"], "seq": r["seq"], "ts": r["ts"]}
            if r["kind"] == "assistant":
                items.append({**base, "from": "agent", "text": d.get("text", "")})
            elif r["kind"] == "question":
                qs = d.get("questions") or [{"text": d.get("question", ""), "options": d.get("options", [])}]
                items.append({**base, "from": "agent", "type": "question", "questions": qs,
                              "text": " ".join(q.get("text", "") for q in qs)})
            elif d.get("event") == "human_message":
                items.append({**base, "from": "human", "text": d.get("text", ""), **({"attachment": d["attachment"]} if "attachment" in d else {})})
        pending = [dict(a) | {"payload": json.loads(a["payload"])} for a in c.execute(
            "SELECT ap.* FROM approval ap JOIN agent a ON a.project_id = ap.project_id AND a.id = ap.agent_id"
            " WHERE ap.project_id = ? AND ap.gate = 'stuck' AND ap.status = 'open' AND a.role_id = ?", (pid, role))]
        return {"items": items[-limit:], "pending_questions": pending, "run_id": self.live_run(pid, role)}

    async def brief_update(self, pid: str, agent_id: str, section: str, text: str | None, complete: bool | None) -> str:
        with self.conn() as c:
            p = self.project(c, pid)
            b = brief.update_section(c, self.bus, p, section, text, complete, actor_type="agent", actor_id=agent_id)
        return f"ok. {b['required_complete']} of {b['required_total']} required sections complete."

    def sign_brief(self, c, pid: str) -> dict:
        p = self.project(c, pid)
        self.require_phase(p, "intake")
        b = brief.get_brief(c, p)
        if not b["signable"]:
            raise GateError(409, "BRIEF_EMPTY", "the brief has no vision yet; talk to the analyst first")
        open_n = [s["section"] for s in b["sections"] if s["required"] and not s["complete"]]
        res = approvals.raise_gate(c, self.bus, pid, "phase", "Sign the brief",
                                   payload={"phase_id": "intake", "incomplete": open_n})
        return self._gate_out(c, res)

    # Design ----------------------------------------------------------------------------------

    def designer_prompt(self, c, project: dict, extra: str | None = None, version: int | None = None) -> str:
        b = brief.get_brief(c, project)
        parts = [f"Design for project '{project['name']}'. You are the designer. Save every screen with "
                 "moshpit_design_write (one self-contained HTML page per screen; moshpit renders the pictures).",
                 "", "The signed brief:"]
        parts += [f"## {s['title']}\n{s['text']}" for s in b["sections"] if s["text"]]
        if version:
            screens = ", ".join(s["id"] for s in design.read_screens(project["repo_path"], version)) or "none yet"
            parts += ["", f"You are working on version v{version}. Screens so far: {screens}."]
        if extra:
            parts += ["", extra]
        return "\n".join(parts)

    async def start_design(self, pid: str) -> dict:
        with self.conn() as c:
            p = self.project(c, pid)
            self.require_phase(p, "design")
            if design.current_version(c, pid):
                raise GateError(409, "DESIGN_STARTED", "the design already has a version; use request-changes for the next one")
            design._ensure_row(c, pid, 1)
            c.commit()
            prompt = self.designer_prompt(c, p, version=1)
        return await self._start(pid, "designer", prompt)

    async def design_write(self, pid: str, agent_id: str, screen: str, html: str, title: str | None) -> str:
        def work() -> dict:
            with self.conn() as c:
                return design.write_mockup(c, self.bus, self.project(c, pid), screen, html, title,
                                           actor_type="agent", actor_id=agent_id)
        res = await asyncio.to_thread(work)
        note = f" Warning: {res['warning']}" if res["warning"] else " Rendered desktop and phone pictures."
        return f"saved v{res['version']}/{screen}.{note}"

    async def request_changes(self, pid: str, note: str | None) -> dict:
        with self.conn() as c:
            p = self.project(c, pid)
            self.require_phase(p, "design")
            cur = design.current_version(c, pid)
            if not cur:
                raise GateError(409, "NO_DESIGN", "there is no design version yet")
            open_c = design.list_comments(c, pid, cur, "open")
            if not open_c and not (note or "").strip():
                raise GateError(422, "NO_FEEDBACK", "pin at least one open comment or give a note")
            new = await asyncio.to_thread(self._next_version, pid)
            feedback = design.feedback_text(open_c, note)
            text = (f"The human asks for changes to v{cur}. Version v{new} is a copy of it; change the screens with "
                    f"moshpit_design_write.\n\nOpen comments:\n{feedback}")
            audit.record(c, pid, "requested design changes", "design", f"v{new}",
                         {"from": cur, "comments": len(open_c)}, actor_id=self.actor)
            c.commit()
            prompt = self.designer_prompt(c, p, text, new)
        live = self.live_run(pid, "designer")
        if live:
            try:
                await self.get_mgr().send_message(pid, live, text)
            except RunError as e:
                raise GateError(e.status, e.code, e.message)
            run_id = live
        else:
            run_id = (await self._start(pid, "designer", prompt))["id"]
        return {"version": new, "run_id": run_id, "comments_sent": len(open_c)}

    def _next_version(self, pid: str) -> int:
        with self.conn() as c:
            return design.next_version(c, self.bus, self.project(c, pid), actor_id=self.actor)

    def approve_design(self, c, pid: str, version: int | None) -> dict:
        p = self.project(c, pid)
        self.require_phase(p, "design")
        version = version or design.current_version(c, pid)
        if not version or not design.read_screens(p["repo_path"], version):
            raise GateError(409, "NO_DESIGN", "there is no design version with screens to approve")
        n_open = len(design.list_comments(c, pid, version, "open"))
        res = approvals.raise_gate(c, self.bus, pid, "phase", f"Approve design v{version}",
                                   payload={"phase_id": "design", "version": version, "open_comments": n_open})
        return self._gate_out(c, res)

    # Build -----------------------------------------------------------------------------------

    async def start_planning(self, pid: str) -> dict:
        with self.conn() as c:
            p = self.project(c, pid)
            self.require_phase(p, "build")
            design.write_accepted(c, p)
            b = brief.get_brief(c, p)
            v = design.accepted_version(c, pid)
            roles = [f"{r['id']}: {r['purpose']}" for r in c.execute(
                "SELECT id, purpose FROM role WHERE project_id = ? AND status = 'active'", (pid,))]
            prompt = [f"Build planning for project '{p['name']}'. You are the planner. Write the roadmap, specs and tasks "
                      "with moshpit_plan_write.", "", "The approved brief:"]
            prompt += [f"## {s['title']}\n{s['text']}" for s in b["sections"] if s["text"]]
            if v:
                screens = ", ".join(s["id"] for s in design.read_screens(p["repo_path"], v))
                prompt += ["", f"Accepted design: v{v}, screens {screens}, in .moshpit/design/v{v}/."]
            prompt += ["", "Roles you can give tasks to:"] + [f"- {r}" for r in roles]
        return await self._start(pid, "planner", "\n".join(prompt))

    async def plan_write(self, pid: str, agent_id: str, plan_doc: dict) -> str:
        with self.conn() as c:
            res = plan.write_plan(c, self.bus, self.project(c, pid), plan_doc, agent_id=agent_id)
        return (f"ok. Created {len(res['tasks'])} task(s): " + ", ".join(t["task_id"] for t in res["tasks"]) +
                ". Each has a spec gate; the human approves the specs.")

    async def assign(self, pid: str, tid: str, agent_id: str | None = None) -> dict:
        with self.conn() as c:
            t = tasks.get(c, pid, tid)
            if t["status"] != "ready":
                raise GateError(409, "TASK_NOT_READY", f"task {tid} is {t['status']}; only ready tasks are assigned")
            agent_id = agent_id or self.pick_agent(c, pid, t["role_id"] or DEFAULT_ROLE)
        try:
            return await self.get_mgr().start_run(pid, agent_id, tid, actor_id=self.actor)
        except RunError as e:
            raise GateError(e.status, e.code, e.message)

    async def dispatch(self, pid: str) -> dict:
        """Assign every ready task to a free agent of its role. Tasks without a free agent stay ready."""
        with self.conn() as c:
            self.project(c, pid)
            ready = [r["id"] for r in c.execute("SELECT id FROM task WHERE project_id = ? AND status = 'ready' ORDER BY rowid", (pid,))]
        started, waiting = [], []
        for tid in ready:
            try:
                run = await self.assign(pid, tid)
                started.append({"task_id": tid, "run_id": run["id"], "agent_id": run["agent_id"]})
            except GateError as e:
                waiting.append({"task_id": tid, "code": e.code})
        return {"started": started, "waiting": waiting}

    # review: checks then reviewer ------------------------------------------------------------

    def on_task_review(self, pid: str, tid: str, agent_id: str, run_id: str) -> None:
        """A builder called moshpit_done and the task is in review. Run checks and the reviewer on their own."""
        if self.auto_review:
            self._spawn(self._after_build(pid, tid, run_id))

    async def _after_build(self, pid: str, tid: str, run_id: str) -> None:
        try:
            await self._wait_run_end(pid, run_id)
            out = await self.run_checks(pid, tid, auto=True)
            if out["passed"]:
                await self.start_review(pid, tid)
        except GateError as e:
            with self.conn() as c:
                audit.record(c, pid, "review step failed", "task", tid, {"code": e.code, "message": e.message},
                             actor_type="moshpit", actor_id="moshpit")
                c.commit()
            publish(self.bus, pid, "review", task_id=tid, event="error", code=e.code)

    async def run_checks(self, pid: str, tid: str, auto: bool = False) -> dict:
        """Run tests (and the eval) in the task worktree. On failure the task goes back to building (or stuck)."""
        mgr = self.get_mgr()

        def work():
            with self.conn() as c:
                p, t = self.project(c, pid), tasks.get(c, pid, tid)
                if t["status"] not in ("review", "building"):
                    raise GateError(409, "BAD_TASK_STATE", f"task {tid} is {t['status']}; checks run in building or review")
                return checks.run_checks(c, self.bus, p, t, mgr.data_dir, timeout=self.check_timeout)
        results = await asyncio.to_thread(work)
        passed = all(r["outcome"] == "pass" for r in results)
        restarted = None
        if not passed and auto:
            restarted = await self._send_back(pid, tid, "tests failed:\n" + "\n".join(
                f"[{r['kind']}] {r['outcome']}\n{r['log_tail']}" for r in results if r["outcome"] != "pass"))
        return {"passed": passed, "results": results, "next": restarted}

    async def _send_back(self, pid: str, tid: str, text: str) -> str:
        """Failed checks or a review with changes: back to building and the builder works on it again."""
        with self.conn() as c:
            t = tasks.get(c, pid, tid)
            if t["status"] != "review":
                return "unchanged"
            fails = checks.failed_runs(c, pid, tid)
            if fails >= self.max_test_failures:
                out = tasks.apply_transition(c, pid, tid, "stuck", actor_type="moshpit", actor_id="moshpit",
                                             note=f"{fails} failed test runs", via="checks")
                c.commit()
                tasks.publish_task(self.bus, pid, out)
                return "stuck"
            out = tasks.apply_transition(c, pid, tid, "building", actor_type="moshpit", actor_id="moshpit",
                                         note="sent back to the builder", via="checks")
            c.commit()
            tasks.publish_task(self.bus, pid, out)
            builder = t["agent_id"]
        prompt = f"Task {tid} was sent back to you.\n\n{text}\n\nFix it, commit, and call moshpit_done again."
        try:
            await self.get_mgr().start_run(pid, builder, tid, prompt, actor_id="moshpit")
        except RunError as e:
            with self.conn() as c:
                audit.record(c, pid, "could not restart builder", "task", tid, {"code": e.code}, actor_type="moshpit",
                             actor_id="moshpit")
                c.commit()
            return "builder_not_started"
        return "building"

    async def start_review(self, pid: str, tid: str) -> dict:
        """Start the reviewer agent on the task branch (it reads the diff and may run tests)."""
        with self.conn() as c:
            p, t = self.project(c, pid), tasks.get(c, pid, tid)
            if t["status"] != "review":
                raise GateError(409, "NOT_IN_REVIEW", f"task {tid} is {t['status']}, not in review")
            reviewer = self.pick_agent(c, pid, "reviewer")
            res = checks.latest(c, pid, tid)
            summary = ", ".join(f"{k}: {v['outcome']}" for k, v in res.items()) or "no check results"
            spec = f"Spec: .moshpit/specs/{t['item_id']}.md\n" if t["item_id"] else ""
            builder = t["agent_id"]
        prompt = (f"Review task {tid}: {t['title']}\nBranch {t['branch']} against {p['main_branch']}. "
                  f"See the diff with `git diff {p['main_branch']}...{t['branch']}`.\n{spec}Checks: {summary}.\n\n"
                  "Check the diff against the spec and the rules. Report with moshpit_review_report: verdict approve or "
                  "changes, and findings (blocking or advisory, with file and line).")
        try:
            run = await self.get_mgr().start_run(pid, reviewer, tid, prompt, actor_id="moshpit")
        except RunError as e:
            raise GateError(e.status, e.code, e.message)
        with self.conn() as c:  # the task keeps its builder as agent; the reviewer is on the run
            c.execute("UPDATE task SET agent_id = ? WHERE project_id = ? AND id = ?", (builder, pid, tid))
            audit.record(c, pid, "started review", "task", tid, {"reviewer": reviewer, "run": run["id"]},
                         actor_type="moshpit", actor_id="moshpit")
            c.commit()
        publish(self.bus, pid, "review", task_id=tid, event="started", run_id=run["id"])
        return run

    async def review_report(self, pid: str, agent_id: str, run_id: str, tid: str | None, verdict: str, summary: str,
                            findings: list[dict]) -> str:
        if not tid:
            raise ValueError("a review belongs to a task")
        if verdict not in ("approve", "changes"):
            raise ValueError("verdict must be approve or changes")
        clean = []
        for f in findings:
            sev = f.get("severity", "advisory")
            if sev not in ("blocking", "advisory"):
                raise ValueError("severity must be blocking or advisory")
            clean.append({"severity": sev, "file": f.get("file"), "line": f.get("line"), "text": str(f.get("text", ""))})
        if verdict == "approve" and any(f["severity"] == "blocking" for f in clean):
            raise ValueError("a review with blocking findings must have verdict changes")
        with self.conn() as c:
            c.execute("INSERT INTO review (project_id, uid, task_id, run_id, verdict, summary, findings, created_at)"
                      " VALUES (?,?,?,?,?,?,?,?)", (pid, db.new_uid(), tid, run_id, verdict, summary, db.dumps(clean), db.now()))
            audit.record(c, pid, "reported review", "task", tid, {"verdict": verdict, "findings": len(clean)},
                         actor_type="agent", actor_id=agent_id)
            c.commit()
        publish(self.bus, pid, "review", task_id=tid, event="reported", verdict=verdict)
        if verdict == "changes":
            text = f"Review of {tid}: {summary}\n" + "\n".join(
                f"- [{f['severity']}] {f['file'] or ''}{':' + str(f['line']) if f['line'] else ''} {f['text']}" for f in clean)
            self._spawn(self._send_back(pid, tid, text))
            return "ok. The task goes back to the builder."
        return "ok. The task waits for the merge gate."

    def review_of(self, c, pid: str, tid: str) -> list[dict]:
        return [dict(r) | {"findings": json.loads(r["findings"])} for r in c.execute(
            "SELECT * FROM review WHERE project_id = ? AND task_id = ? ORDER BY rowid", (pid, tid))]

    # merge -----------------------------------------------------------------------------------

    def request_merge(self, c, pid: str, tid: str) -> dict:
        p, t = self.project(c, pid), tasks.get(c, pid, tid)
        if t["status"] != "review":
            raise GateError(409, "NOT_IN_REVIEW", f"task {tid} is {t['status']}, not in review")
        ok, why = checks.passing(c, p, t)
        if not ok:
            raise GateError(409, "CHECKS_REQUIRED", f"task {tid}: {why}")
        rev = self.review_of(c, pid, tid)
        if rev and rev[-1]["verdict"] == "changes":
            raise GateError(409, "REVIEW_CHANGES", f"task {tid}: the latest review asked for changes")
        res = approvals.raise_gate(c, self.bus, pid, "merge", f"Merge {t['branch']}: {t['title']}", task_id=tid,
                                   role=t["role_id"], payload={"branch": t["branch"], "reviewed": bool(rev),
                                                               "results": {k: v["outcome"] for k, v in checks.latest(c, pid, tid).items()}})
        return self._gate_out(c, res)

    def merge(self, c, pid: str, tid: str) -> dict:
        return merge.merge_task(c, self.bus, self.project(c, pid), tasks.get(c, pid, tid),
                                actor_type="human", actor_id=self.actor)

    # gate side effects of the flow -----------------------------------------------------------

    def _gate_out(self, c, res) -> dict:
        out = {"outcome": res.outcome, "approval": res.approval}
        if res.outcome == "approved" and res.approval:
            out["effects"] = self.after_decision(c, res.approval)
        return out

    def after_decision(self, c, a: dict) -> dict:
        """Called after an approval was approved over HTTP (or by auto): do what the flow needs next."""
        if a["status"] != "approved":
            return {}
        pid, fx = a["project_id"], {}
        p = self.project(c, pid)
        if a["gate"] == "phase":
            phase = a["payload"].get("phase_id")
            if phase == "design":
                design.write_accepted(c, p)
            elif phase == "intake":
                vision = brief.read_sections(p["repo_path"]).get("vision")
                if vision:
                    (Path(p["repo_path"]) / ".moshpit" / "vision.md").write_text(f"# Vision\n\n{vision}\n")
                    commit_paths(p["repo_path"], [".moshpit/vision.md"], "Write vision from the signed brief")
            self._stop_phase_runs(pid, phase)
        elif a["gate"] == "merge" and a["task_id"]:
            try:
                r = self.merge(c, pid, a["task_id"])
                fx["merge"] = {"outcome": "merged", "commit": r["merge_commit"]}
            except merge.MergeConflict as e:
                fx["merge"] = {"outcome": "conflict", "files": e.files}
            except GateError as e:
                fx["merge"] = {"outcome": "failed", "code": e.code, "message": e.message}
        return fx

    def _stop_phase_runs(self, pid: str, phase: str | None) -> None:
        """The phase is done: its analyst or designer session is no longer needed."""
        role = {"intake": "analyst", "design": "designer"}.get(phase or "")
        run = self.live_run(pid, role) if role else None
        if not run:
            return
        with contextlib.suppress(Exception):  # only works from an HTTP worker thread; otherwise the run just idles
            anyio.from_thread.run(self.get_mgr().stop, pid, run)
