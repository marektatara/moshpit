"""Lead agent driver: starts the lead run, tells it about approvals set to `lead`, hands it over daily.

The lead decides through the moshpit_decide and moshpit_escalate tools of its own session
(runs/manager.py). This module only starts it, nudges it and schedules the handoff.
"""

import asyncio
import contextlib
import time
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from typing import Callable

from moshpit import audit, db
from moshpit.digest import approval_message, build_digest
from moshpit.events import EventBus
from moshpit.runs.manager import RunError, RunManager

DAY_S = 24 * 3600
RETRY_CODES = ("TURN_RUNNING", "SEAT_PAUSED", "RUN_NOT_ACTIVE")


class LeadAgent:
    def __init__(self, get_mgr: Callable[[], RunManager], db_path: Path | str, bus: EventBus, *,
                 auto_start: bool = False, daily_s: float = DAY_S, tick_s: float = 60.0,
                 poll_s: float = 0.5, clock: Callable[[], float] = time.time, max_tries: int = 600):
        """auto_start: start the lead run on demand when an approval goes to the lead. Off in tests."""
        self.get_mgr, self.db_path, self.bus = get_mgr, Path(db_path), bus
        self.auto_start, self.daily_s, self.tick_s, self.poll_s = auto_start, daily_s, tick_s, poll_s
        self.clock, self.max_tries = clock, max_tries
        self._pending: dict[str, list[str]] = defaultdict(list)
        self._senders: dict[str, asyncio.Task] = {}
        self._tasks: list[asyncio.Task] = []
        self._queue: asyncio.Queue | None = None
        self._restarts: dict[str, list[float]] = defaultdict(list)
        self.restart_base_s, self.restart_window_s, self.max_restarts = 10.0, 1800.0, 3

    # crash restart ---------------------------------------------------------------------------

    async def on_lead_exit(self, project_id: str, run_id: str, reason: str) -> bool:
        """The lead run failed (crash, error). Start a fresh lead with a new digest, after a backoff.
        At most `max_restarts` in `restart_window_s`; after that the human must start it."""
        if not self.auto_start:
            return False
        now = self.clock()
        recent = [t for t in self._restarts[project_id] if now - t < self.restart_window_s]
        conn = db.connect(self.db_path)
        try:
            if len(recent) >= self.max_restarts:
                audit.record(conn, project_id, "gave up restarting lead", "run", run_id,
                             {"reason": reason, "restarts": len(recent)}, actor_type="moshpit", actor_id="moshpit")
                conn.commit()
                return False
        finally:
            conn.close()
        self._restarts[project_id] = [*recent, now]
        await asyncio.sleep(self.restart_base_s * 2 ** len(recent))
        new_id, started = await self.ensure(project_id)
        conn = db.connect(self.db_path)
        try:
            audit.record(conn, project_id, "restarted lead", "run", new_id,
                         {"after": run_id, "reason": reason, "started": started},
                         actor_type="moshpit", actor_id="moshpit")
            conn.commit()
        finally:
            conn.close()
        return started

    # digest and start ------------------------------------------------------------------------

    def digest(self, project_id: str) -> str:
        conn = db.connect(self.db_path)
        try:
            return build_digest(conn, project_id)
        finally:
            conn.close()

    async def ensure(self, project_id: str) -> tuple[str, bool]:
        """Return (run id, started) of the lead run, starting one with a fresh digest if none is live."""
        mgr = self.get_mgr()
        live = mgr.lead_runs(project_id)
        if live:
            return live[0][1], False
        run = await mgr.start_lead(project_id)
        return run["id"], True

    # approvals -------------------------------------------------------------------------------

    async def start(self) -> None:
        """Listen for approvals and run the daily check. Call from the app's event loop."""
        q = self.bus.subscribe()
        self._tasks = [asyncio.create_task(self._listen(q)), asyncio.create_task(self._ticker())]
        self._queue = q

    async def stop(self) -> None:
        for t in [*self._tasks, *self._senders.values()]:
            t.cancel()
        for t in [*self._tasks, *self._senders.values()]:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await t
        self._tasks, self._senders = [], {}
        if self._queue:
            self.bus.unsubscribe(self._queue)

    async def _listen(self, q: asyncio.Queue) -> None:
        while True:
            ev = await q.get()
            if ev.get("kind") == "approval" and ev.get("event") in ("created", "moved") and ev.get("mode") == "lead" \
                    and ev.get("status") == "open":
                with contextlib.suppress(Exception):  # one bad event must not stop the listener
                    await self.on_lead_approval(ev["project_id"], ev["approval_id"])

    async def on_lead_approval(self, project_id: str, approval_id: str) -> None:
        """An approval now waits for the lead. Message the running lead, or start one (its digest lists it)."""
        mgr = self.get_mgr()
        if not mgr.lead_runs(project_id):
            if not self.auto_start:
                return
            await self.ensure(project_id)
            return
        conn = db.connect(self.db_path)
        try:
            text = approval_message(conn, project_id, approval_id)
        finally:
            conn.close()
        self._pending[project_id].append(text)
        t = self._senders.get(project_id)
        if not t or t.done():
            self._senders[project_id] = asyncio.create_task(self._deliver(project_id))

    async def _deliver(self, project_id: str) -> None:
        """Send the waiting messages as one message. The lead may be mid-turn: try again shortly."""
        for _ in range(self.max_tries):
            if not self._pending[project_id]:
                return
            mgr = self.get_mgr()
            runs = mgr.lead_runs(project_id)
            if not runs:  # the lead ended: a fresh one gets the digest, which lists what is open
                self._pending[project_id].clear()
                if self.auto_start:
                    await self.ensure(project_id)
                return
            text = "\n\n".join(self._pending[project_id])
            try:
                await mgr.send_message(project_id, runs[0][1], text)
            except RunError as e:
                if e.code not in RETRY_CODES:
                    raise
                await asyncio.sleep(self.poll_s)
                continue
            self._pending[project_id].clear()
            return

    # daily handoff ---------------------------------------------------------------------------

    async def _ticker(self) -> None:
        while True:
            await asyncio.sleep(self.tick_s)
            with contextlib.suppress(Exception):
                await self.tick()

    async def tick(self) -> list[str]:
        """Start a handoff for every live lead session that is older than a day. Returns their run ids."""
        mgr = self.get_mgr()
        due = []
        conn = db.connect(self.db_path)
        try:
            for pid, run_id in mgr.lead_runs():
                row = conn.execute("SELECT started_at FROM run WHERE project_id = ? AND id = ?",
                                   (pid, run_id)).fetchone()
                if row and self.clock() - datetime.fromisoformat(row["started_at"]).timestamp() >= self.daily_s:
                    due.append((pid, run_id))
        finally:
            conn.close()
        for pid, run_id in due:
            with contextlib.suppress(RunError):
                await mgr.request_handoff(pid, run_id)
        return [r for _, r in due]
